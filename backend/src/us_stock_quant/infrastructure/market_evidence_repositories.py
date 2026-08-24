from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from us_stock_quant.domain.market_evidence import (
    EvidenceReceipt,
    EvidenceRequest,
    MarketEvidenceRow,
)
from us_stock_quant.infrastructure.alpaca_sip_provider import CapturedEvidence
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.market_evidence_store import MarketEvidenceStore
from us_stock_quant.infrastructure.orm import MarketEvidenceReceiptORM, MarketEvidenceRowORM

_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class MarketEvidenceProvider(Protocol):
    def fetch(self, request: EvidenceRequest) -> CapturedEvidence: ...


def _aware(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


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
        request = EvidenceRequest.sip_daily_bars(symbols, start, end)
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

    def capture(
        self,
        request: EvidenceRequest,
        provider: MarketEvidenceProvider | None = None,
    ) -> EvidenceReceipt:
        selected = provider or self.provider
        if (
            not isinstance(request, EvidenceRequest)
            or selected is None
            or not hasattr(selected, "fetch")
        ):
            raise ValueError("market evidence capture request is invalid")
        captured = selected.fetch(request)
        if not isinstance(captured, CapturedEvidence) or captured.request != request:
            raise ValueError("provider returned a different request")
        for page in captured.pages:
            if hashlib.sha256(page.content).hexdigest() != page.sha256:
                raise ValueError("provider page checksum is invalid")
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
                    for row in captured.rows:
                        session.add(
                            MarketEvidenceRowORM(
                                checksum=row.checksum,
                                receipt_id=receipt.id,
                                session=row.session,
                                ticker=row.ticker,
                                open=row.open,
                                high=row.high,
                                low=row.low,
                                close=row.close,
                                volume=row.volume,
                                trade_count=row.trade_count,
                                vwap=row.vwap,
                                available_at=row.available_at,
                            )
                        )
                    session.flush()
                else:
                    self._validate_receipt_row(existing, receipt, request, relative)
        except IntegrityError:
            stored = self._load_receipt(receipt.id)
            if stored != receipt:
                self._discard_if_unreferenced(receipt)
                raise ValueError("immutable market evidence conflict") from None
            return stored
        except Exception:
            self._discard_if_unreferenced(receipt)
            raise
        self.store.verify(receipt, request)
        return receipt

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
        ):
            raise ValueError("raw market evidence capture is invalid")
        for page in pages:
            if hashlib.sha256(page.content).hexdigest() != page.sha256:
                raise ValueError("provider page checksum is invalid")
        receipt = EvidenceReceipt.create_pages(
            request=request,
            page_checksums=tuple(page.sha256 for page in pages),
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
        if restored.checksum != row.checksum:
            raise ValueError("stored market evidence row is invalid")
        return restored

    def daily_bars(self, receipt_id: str) -> tuple[MarketEvidenceRow, ...]:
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

    def receipt(self, receipt_id: str) -> EvidenceReceipt:
        return self._load_receipt(receipt_id)

    def request(self, receipt_id: str) -> EvidenceRequest:
        receipt = self._load_receipt(receipt_id)
        with self.database.session_factory() as session:
            row = session.get(MarketEvidenceReceiptORM, receipt.id)
            if row is None:
                raise LookupError("market evidence receipt was not found")
            request = _request_from_json(row.request_json)
        if request.checksum != receipt.request_checksum:
            raise ValueError("stored market evidence request is invalid")
        return request

    def receipt_path(self, receipt_id: str) -> Path:
        receipt = self._load_receipt(receipt_id)
        return self.store.runtime_root / self.store.path_for(receipt.id) / "manifest.json"


__all__ = ["MarketEvidenceRepository"]
