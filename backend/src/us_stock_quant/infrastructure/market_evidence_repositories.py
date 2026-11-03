from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Protocol

from sqlalchemy import insert, select
from sqlalchemy.exc import IntegrityError

from us_stock_quant.domain.calendar import TradingCalendar
from us_stock_quant.domain.market_evidence import (
    EvidenceReceipt,
    EvidenceRequest,
    MarketEvidenceRow,
)
from us_stock_quant.infrastructure.alpaca_sip_provider import CapturedEvidence
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.market_evidence_store import MarketEvidenceStore
from us_stock_quant.infrastructure.massive_evidence_window import (
    MassiveEvidencePart,
    MassiveEvidenceWindow,
    combine_massive_evidence,
)
from us_stock_quant.infrastructure.orm import MarketEvidenceReceiptORM, MarketEvidenceRowORM

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_PARSER_VERSION = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_ROW_INSERT_CHUNK = 5_000


class MarketEvidenceProvider(Protocol):
    def fetch(self, request: EvidenceRequest) -> CapturedEvidence: ...


def _aware(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _stored_row_identity(receipt_id: str, row_checksum: str) -> str:
    if _SHA256.fullmatch(receipt_id) is None or _SHA256.fullmatch(row_checksum) is None:
        raise ValueError("market evidence row identity is invalid")
    return hashlib.sha256(
        f"northstar-market-evidence-row-v2\0{receipt_id}\0{row_checksum}".encode()
    ).hexdigest()


def _request_json(request: EvidenceRequest) -> dict[str, object]:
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


def _request_from_json(value: object) -> EvidenceRequest:
    if not isinstance(value, dict) or set(value) != {
        "provider",
        "kind",
        "symbols",
        "start",
        "end",
        "feed",
        "timeframe",
        "adjustment",
        "checksum",
    }:
        raise ValueError("stored market evidence request is invalid")
    if (
        not isinstance(value["symbols"], list)
        or any(type(item) is not str for item in value["symbols"])
        or type(value["start"]) is not str
        or type(value["end"]) is not str
    ):
        raise ValueError("stored market evidence request is invalid")
    symbols = tuple(value["symbols"])
    start = date.fromisoformat(value["start"])
    end = date.fromisoformat(value["end"])
    if value["provider"] == "alpaca_sip" and value["kind"] == "daily_bars":
        adjustment = value["adjustment"]
        if adjustment not in {"raw", "all"}:
            raise ValueError("stored market evidence request is invalid")
        request = EvidenceRequest.sip_daily_bars(
            symbols,
            start,
            end,
            adjustment=adjustment,
        )
    elif value["provider"] == "massive_bars" and value["kind"] == "daily_bars":
        request = EvidenceRequest.massive_daily_bars(symbols, start, end)
    elif value["provider"] == "cboe_indices" and value["kind"] == "daily_bars":
        request = EvidenceRequest.cboe_vix_daily_bars(start, end)
    elif (
        value["provider"]
        in {
            "alpaca_corporate_actions",
            "massive_corporate_actions",
        }
        and value["kind"] == "corporate_actions"
    ):
        request = EvidenceRequest.corporate_actions(value["provider"], symbols, start, end)
    else:
        raise ValueError("stored market evidence request is invalid")
    if _request_json(request) != value:
        raise ValueError("stored market evidence request is invalid")
    return request


class MarketEvidenceRepository:
    def __init__(
        self,
        database: Database,
        store: MarketEvidenceStore,
        *,
        provider: MarketEvidenceProvider | None = None,
        after_publish: Callable[[], None] | None = None,
    ) -> None:
        self.database = database
        self.store = store
        self.provider = provider
        self._after_publish = after_publish
        self._recent_rows: dict[
            str,
            tuple[EvidenceReceipt, EvidenceRequest, tuple[MarketEvidenceRow, ...]],
        ] = {}

    def capture(
        self,
        request: EvidenceRequest,
        provider: MarketEvidenceProvider | None = None,
        *,
        progress: Callable[[int, int], None] | None = None,
    ) -> EvidenceReceipt:
        selected = provider or self.provider
        if (
            not isinstance(request, EvidenceRequest)
            or selected is None
            or not hasattr(selected, "fetch")
        ):
            raise ValueError("market evidence capture request is invalid")
        fetch = selected.fetch
        captured = fetch(request) if progress is None else fetch(request, progress=progress)
        if not isinstance(captured, CapturedEvidence) or captured.request != request:
            raise ValueError("provider returned a different request")
        if _PARSER_VERSION.fullmatch(captured.parser_version) is None:
            raise ValueError("market evidence parser version is invalid")
        for page in captured.pages:
            if hashlib.sha256(page.content).hexdigest() != page.sha256:
                raise ValueError("provider page checksum is invalid")
        equivalent = self._equivalent_receipt(request, captured)
        if equivalent is not None:
            self._remember(equivalent, request, captured.rows)
            return equivalent
        receipt = EvidenceReceipt.create(
            request=request,
            page_checksums=tuple(page.sha256 for page in captured.pages),
            rows=captured.rows,
            received_at=captured.received_at,
            parser_version=captured.parser_version,
        )
        relative = self.store.publish(receipt, captured)
        try:
            if self._after_publish is not None:
                self._after_publish()
            with self.database.session_factory.begin() as session:
                existing = session.get(MarketEvidenceReceiptORM, receipt.id)
                if existing is None:
                    session.add(
                        MarketEvidenceReceiptORM(
                            id=receipt.id,
                            provider=request.provider,
                            kind=request.kind,
                            request_checksum=receipt.request_checksum,
                            content_checksum=receipt.content_checksum,
                            request_json=_request_json(request),
                            page_checksums_json=list(receipt.page_checksums),
                            parser_version=receipt.parser_version,
                            relative_path=relative.as_posix(),
                            received_at=receipt.received_at,
                            created_at=receipt.received_at,
                        )
                    )
                    row_insert = insert(MarketEvidenceRowORM)
                    for offset in range(0, len(captured.rows), _ROW_INSERT_CHUNK):
                        session.execute(
                            row_insert,
                            [
                                {
                                    "checksum": _stored_row_identity(receipt.id, row.checksum),
                                    "receipt_id": receipt.id,
                                    "session": row.session,
                                    "ticker": row.ticker,
                                    "open": row.open,
                                    "high": row.high,
                                    "low": row.low,
                                    "close": row.close,
                                    "volume": row.volume,
                                    "trade_count": row.trade_count,
                                    "vwap": row.vwap,
                                    "available_at": row.available_at,
                                }
                                for row in captured.rows[offset : offset + _ROW_INSERT_CHUNK]
                            ],
                        )
                    session.flush()
                else:
                    self._validate_receipt_row(existing, receipt, request, relative)
        except IntegrityError:
            try:
                stored = self._load_receipt(receipt.id)
            except LookupError:
                stored = self._equivalent_receipt(request, captured)
                if stored is None:
                    self._discard_if_unreferenced(receipt)
                    raise ValueError("immutable market evidence conflict") from None
            if stored != receipt:
                if stored.row_checksums != tuple(row.checksum for row in captured.rows):
                    self._discard_if_unreferenced(receipt)
                    raise ValueError("immutable market evidence conflict") from None
                self._discard_if_unreferenced(receipt)
            return stored
        except Exception:
            self._discard_if_unreferenced(receipt)
            raise
        self.store.verify(receipt, request)
        self._remember(receipt, request, captured.rows)
        return receipt

    def _equivalent_receipt(
        self,
        request: EvidenceRequest,
        captured: CapturedEvidence,
    ) -> EvidenceReceipt | None:
        with self.database.session_factory() as session:
            candidates = tuple(
                session.scalars(
                    select(MarketEvidenceReceiptORM)
                    .where(
                        MarketEvidenceReceiptORM.request_checksum == request.checksum,
                        MarketEvidenceReceiptORM.parser_version == captured.parser_version,
                    )
                    .order_by(MarketEvidenceReceiptORM.received_at)
                )
            )
            for candidate in candidates:
                if candidate.request_json != _request_json(request):
                    continue
                equivalent = EvidenceReceipt.create(
                    request=request,
                    page_checksums=tuple(candidate.page_checksums_json),
                    rows=captured.rows,
                    received_at=_aware(candidate.received_at),
                    parser_version=captured.parser_version,
                )
                expected_relative = self.store.path_for(equivalent.id)
                if (
                    candidate.id == equivalent.id
                    and candidate.content_checksum == equivalent.content_checksum
                ):
                    self._validate_receipt_row(
                        candidate,
                        equivalent,
                        request,
                        expected_relative,
                    )
                    self.store.verify(equivalent, request)
                    return equivalent
            else:
                return None
        return None

    def _equivalent_raw_receipt(
        self,
        request: EvidenceRequest,
        *,
        page_checksums: tuple[str, ...],
        parser_version: str,
    ) -> EvidenceReceipt | None:
        with self.database.session_factory() as session:
            candidates = tuple(
                session.scalars(
                    select(MarketEvidenceReceiptORM)
                    .where(
                        MarketEvidenceReceiptORM.request_checksum == request.checksum,
                        MarketEvidenceReceiptORM.parser_version == parser_version,
                    )
                    .order_by(MarketEvidenceReceiptORM.received_at)
                )
            )
            for candidate in candidates:
                if candidate.request_json != _request_json(
                    request
                ) or candidate.page_checksums_json != list(page_checksums):
                    continue
                equivalent = EvidenceReceipt.create_pages(
                    request=request,
                    page_checksums=page_checksums,
                    received_at=_aware(candidate.received_at),
                    parser_version=parser_version,
                )
                expected_relative = self.store.path_for(equivalent.id)
                if (
                    candidate.id == equivalent.id
                    and candidate.content_checksum == equivalent.content_checksum
                ):
                    self._validate_receipt_row(
                        candidate,
                        equivalent,
                        request,
                        expected_relative,
                    )
                    self.store.verify(equivalent, request)
                    return equivalent
        return None

    def _remember(
        self,
        receipt: EvidenceReceipt,
        request: EvidenceRequest,
        rows: tuple[MarketEvidenceRow, ...],
    ) -> None:
        self._recent_rows.clear()
        self._recent_rows[receipt.id] = (receipt, request, rows)

    def _cached(
        self,
        receipt_id: str,
        *,
        consume: bool = False,
    ) -> tuple[EvidenceReceipt, EvidenceRequest, tuple[MarketEvidenceRow, ...]] | None:
        cached = (
            self._recent_rows.pop(receipt_id, None)
            if consume
            else self._recent_rows.get(receipt_id)
        )
        if cached is None:
            return None
        receipt, request, rows = cached
        with self.database.session_factory() as session:
            stored = session.get(MarketEvidenceReceiptORM, receipt.id)
            if stored is None:
                raise LookupError("market evidence receipt was not found")
            self._validate_receipt_row(
                stored,
                receipt,
                request,
                self.store.path_for(receipt.id),
            )
        self.store.verify(receipt, request)
        if tuple(row.checksum for row in rows) != receipt.row_checksums:
            raise ValueError("stored market evidence rows are invalid")
        return cached

    def capture_raw(self, captured: object) -> EvidenceReceipt:
        request = getattr(captured, "request", None)
        pages = getattr(captured, "pages", None)
        received_at = getattr(captured, "received_at", None)
        parser_version = getattr(captured, "parser_version", None)
        if (
            not isinstance(request, EvidenceRequest)
            or request.kind != "corporate_actions"
            or not isinstance(pages, tuple)
            or not pages
            or type(received_at) is not datetime
            or type(parser_version) is not str
            or _PARSER_VERSION.fullmatch(parser_version) is None
        ):
            raise ValueError("raw market evidence capture is invalid")
        for page in pages:
            if hashlib.sha256(page.content).hexdigest() != page.sha256:
                raise ValueError("provider page checksum is invalid")
        page_checksums = tuple(page.sha256 for page in pages)
        equivalent = self._equivalent_raw_receipt(
            request,
            page_checksums=page_checksums,
            parser_version=parser_version,
        )
        if equivalent is not None:
            return equivalent
        receipt = EvidenceReceipt.create_pages(
            request=request,
            page_checksums=page_checksums,
            received_at=received_at,
            parser_version=parser_version,
        )
        publication = CapturedEvidence(
            request=request,
            pages=pages,
            rows=(),
            received_at=received_at,
            parser_version=parser_version,
        )
        relative = self.store.publish(receipt, publication)
        try:
            with self.database.session_factory.begin() as session:
                existing = session.get(MarketEvidenceReceiptORM, receipt.id)
                if existing is None:
                    session.add(
                        MarketEvidenceReceiptORM(
                            id=receipt.id,
                            provider=request.provider,
                            kind=request.kind,
                            request_checksum=receipt.request_checksum,
                            content_checksum=receipt.content_checksum,
                            request_json=_request_json(request),
                            page_checksums_json=list(receipt.page_checksums),
                            parser_version=receipt.parser_version,
                            relative_path=relative.as_posix(),
                            received_at=receipt.received_at,
                            created_at=receipt.received_at,
                        )
                    )
                    session.flush()
                else:
                    self._validate_receipt_row(existing, receipt, request, relative)
        except Exception:
            self._discard_if_unreferenced(receipt)
            raise
        self.store.verify(receipt, request)
        return receipt

    def _discard_if_unreferenced(self, receipt: EvidenceReceipt) -> None:
        with self.database.session_factory() as session:
            referenced = session.get(MarketEvidenceReceiptORM, receipt.id) is not None
        if not referenced:
            self.store.discard(receipt)

    @staticmethod
    def _validate_receipt_row(
        row: MarketEvidenceReceiptORM,
        receipt: EvidenceReceipt,
        request: EvidenceRequest,
        relative: Path,
    ) -> None:
        checks = {
            "provider": row.provider == request.provider,
            "kind": row.kind == request.kind,
            "request_checksum": row.request_checksum == receipt.request_checksum,
            "content_checksum": row.content_checksum == receipt.content_checksum,
            "request": row.request_json == _request_json(request),
            "pages": row.page_checksums_json == list(receipt.page_checksums),
            "parser": row.parser_version == receipt.parser_version,
            "path": row.relative_path == relative.as_posix(),
            "received_at": _aware(row.received_at) == receipt.received_at,
        }
        invalid = sorted(field for field, valid in checks.items() if not valid)
        if invalid:
            raise ValueError(f"immutable market evidence conflict: {','.join(invalid)}")

    def _load_receipt(self, receipt_id: str) -> EvidenceReceipt:
        if type(receipt_id) is not str or _SHA256.fullmatch(receipt_id) is None:
            raise ValueError("market evidence identity is invalid")
        with self.database.session_factory() as session:
            receipt_row = session.get(MarketEvidenceReceiptORM, receipt_id)
            if receipt_row is None:
                raise LookupError("market evidence receipt was not found")
            request = _request_from_json(receipt_row.request_json)
            rows = session.scalars(
                select(MarketEvidenceRowORM)
                .where(MarketEvidenceRowORM.receipt_id == receipt_id)
                .order_by(MarketEvidenceRowORM.ticker, MarketEvidenceRowORM.session)
            ).all()
            domain_rows = tuple(self._domain_row(row) for row in rows)
            if domain_rows:
                receipt = EvidenceReceipt.create(
                    request=request,
                    page_checksums=tuple(receipt_row.page_checksums_json),
                    rows=domain_rows,
                    received_at=_aware(receipt_row.received_at),
                    parser_version=receipt_row.parser_version,
                )
            else:
                receipt = EvidenceReceipt.create_pages(
                    request=request,
                    page_checksums=tuple(receipt_row.page_checksums_json),
                    received_at=_aware(receipt_row.received_at),
                    parser_version=receipt_row.parser_version,
                )
            expected_relative = self.store.path_for(receipt.id)
            self._validate_receipt_row(receipt_row, receipt, request, expected_relative)
            if receipt.id != receipt_id:
                raise ValueError("stored market evidence receipt is invalid")
        self.store.verify(receipt, request)
        return receipt

    @staticmethod
    def _domain_row(row: MarketEvidenceRowORM) -> MarketEvidenceRow:
        restored = MarketEvidenceRow.daily_bar(
            session=row.session,
            ticker=row.ticker,
            open=row.open,
            high=row.high,
            low=row.low,
            close=row.close,
            volume=row.volume,
            trade_count=row.trade_count,
            vwap=row.vwap,
            available_at=_aware(row.available_at),
        )
        if row.checksum not in {
            restored.checksum,
            _stored_row_identity(row.receipt_id, restored.checksum),
        }:
            raise ValueError("stored market evidence row is invalid")
        return restored

    def daily_bars(self, receipt_id: str) -> tuple[MarketEvidenceRow, ...]:
        cached = self._cached(receipt_id, consume=True)
        if cached is not None:
            _receipt, request, rows = cached
            if request.kind != "daily_bars":
                raise ValueError("market evidence receipt is not daily bars")
            return rows
        receipt = self._load_receipt(receipt_id)
        with self.database.session_factory() as session:
            receipt_row = session.get(MarketEvidenceReceiptORM, receipt.id)
            if receipt_row is None or receipt_row.kind != "daily_bars":
                raise ValueError("market evidence receipt is not daily bars")
            rows = session.scalars(
                select(MarketEvidenceRowORM)
                .where(MarketEvidenceRowORM.receipt_id == receipt.id)
                .order_by(MarketEvidenceRowORM.ticker, MarketEvidenceRowORM.session)
            ).all()
            result = tuple(self._domain_row(row) for row in rows)
        if tuple(row.checksum for row in result) != receipt.row_checksums:
            raise ValueError("stored market evidence rows are invalid")
        return result

    def massive_window(self, receipt_id: str, *, as_of: datetime) -> MassiveEvidenceWindow:
        """Fill a current Massive capture's holes from verified archived receipts.

        This never performs a request, edits an old receipt, or borrows another
        vendor's prices. The resulting authority lists all contributing parents.
        """
        observed = _aware(as_of)

        def part(identity: str) -> MassiveEvidencePart:
            receipt = self.receipt(identity)
            request = self.request(identity)
            rows = self.daily_bars(identity)
            return MassiveEvidencePart(
                receipt, request, rows, self.store.read_pages(receipt, request)
            )

        base = part(receipt_id)
        window = combine_massive_evidence((base,), as_of=observed)
        expected = {
            (ticker, session)
            for ticker in base.request.symbols
            for session in TradingCalendar().sessions_in_range(base.request.start, base.request.end)
        }
        missing = expected - {(row.ticker, row.session) for row in window.rows}
        if not missing:
            return window
        with self.database.session_factory() as session:
            matching_row = (
                select(MarketEvidenceRowORM.receipt_id)
                .where(
                    MarketEvidenceRowORM.receipt_id == MarketEvidenceReceiptORM.id,
                    MarketEvidenceRowORM.ticker.in_({ticker for ticker, _day in missing}),
                    MarketEvidenceRowORM.session.in_({day for _ticker, day in missing}),
                )
                .exists()
            )
            candidates = tuple(
                session.scalars(
                    select(MarketEvidenceReceiptORM.id)
                    .where(
                        MarketEvidenceReceiptORM.provider == "massive_bars",
                        MarketEvidenceReceiptORM.kind == "daily_bars",
                        MarketEvidenceReceiptORM.parser_version == "massive-raw-bars-v1",
                        MarketEvidenceReceiptORM.id != receipt_id,
                        MarketEvidenceReceiptORM.received_at <= observed,
                        matching_row,
                    )
                    .order_by(
                        MarketEvidenceReceiptORM.received_at.desc(),
                        MarketEvidenceReceiptORM.id.desc(),
                    )
                ).all()
            )
        selected = [base]
        for identity in candidates:
            archived = part(identity)
            if not missing.intersection((row.ticker, row.session) for row in archived.rows):
                continue
            selected.append(archived)
            window = combine_massive_evidence(tuple(selected), as_of=observed)
            missing = expected - {(row.ticker, row.session) for row in window.rows}
            if not missing:
                break
        return window

    def daily_bar_coverage(
        self,
        receipt_id: str,
        session_date: date,
        symbols: tuple[str, ...],
    ) -> tuple[EvidenceRequest, frozenset[str]]:
        if type(receipt_id) is not str or _SHA256.fullmatch(receipt_id) is None:
            raise ValueError("market evidence identity is invalid")
        if type(session_date) is not date:
            raise ValueError("market evidence coverage session is invalid")
        if (
            not isinstance(symbols, tuple)
            or not symbols
            or any(
                type(symbol) is not str
                or not symbol
                or symbol != symbol.strip().upper()
                or len(symbol) > 16
                for symbol in symbols
            )
        ):
            raise ValueError("market evidence coverage symbols are invalid")
        normalized = tuple(sorted(set(symbols)))
        with self.database.session_factory() as session:
            receipt = session.get(MarketEvidenceReceiptORM, receipt_id)
            if receipt is None:
                raise LookupError("market evidence receipt was not found")
            request = _request_from_json(receipt.request_json)
            if (
                receipt.provider != request.provider
                or receipt.kind != "daily_bars"
                or request.kind != "daily_bars"
                or receipt.request_checksum != request.checksum
            ):
                raise ValueError("stored market evidence request is invalid")
            covered: set[str] = set()
            for offset in range(0, len(normalized), 400):
                chunk = normalized[offset : offset + 400]
                covered.update(
                    session.scalars(
                        select(MarketEvidenceRowORM.ticker)
                        .where(
                            MarketEvidenceRowORM.receipt_id == receipt_id,
                            MarketEvidenceRowORM.session == session_date,
                            MarketEvidenceRowORM.ticker.in_(chunk),
                        )
                        .distinct()
                    )
                )
        return request, frozenset(covered)

    def receipt(self, receipt_id: str) -> EvidenceReceipt:
        cached = self._cached(receipt_id)
        if cached is not None:
            return cached[0]
        return self._load_receipt(receipt_id)

    def request(self, receipt_id: str) -> EvidenceRequest:
        cached = self._cached(receipt_id)
        if cached is not None:
            return cached[1]
        receipt = self._load_receipt(receipt_id)
        with self.database.session_factory() as session:
            row = session.get(MarketEvidenceReceiptORM, receipt.id)
            if row is None:
                raise LookupError("market evidence receipt was not found")
            request = _request_from_json(row.request_json)
        if request.checksum != receipt.request_checksum:
            raise ValueError("stored market evidence request is invalid")
        return request

    def verify(self, receipt_id: str) -> Path:
        receipt = self.receipt(receipt_id)
        request = self.request(receipt_id)
        return self.store.verify(receipt, request)

    def raw_pages(self, receipt_id: str) -> tuple[bytes, ...]:
        receipt = self.receipt(receipt_id)
        request = self.request(receipt_id)
        return self.store.read_pages(receipt, request)

    def receipt_path(self, receipt_id: str) -> Path:
        cached = self._cached(receipt_id)
        if cached is not None:
            return self.store.runtime_root / self.store.path_for(cached[0].id) / "manifest.json"
        receipt = self._load_receipt(receipt_id)
        return self.store.runtime_root / self.store.path_for(receipt.id) / "manifest.json"


__all__ = ["MarketEvidenceRepository"]
