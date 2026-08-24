from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Literal

_CHECKSUM = re.compile(r"^[0-9a-f]{64}$")
_TICKER = re.compile(r"^[A-Z0-9-]{1,16}$")
_PROVIDERS = frozenset({"alpaca_sip", "alpaca_corporate_actions", "massive_corporate_actions"})


def _checksum(value: object) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _aware(value: object) -> datetime:
    if type(value) is not datetime or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("market evidence timestamp is invalid")
    return value.astimezone(UTC)


def _symbol(value: object) -> str:
    if type(value) is not str:
        raise ValueError("market evidence request is invalid")
    normalized = value.strip().upper().replace(".", "-")
    if not _TICKER.fullmatch(normalized):
        raise ValueError("market evidence request is invalid")
    return normalized


def _sha256(value: object, *, field: str) -> str:
    if type(value) is not str or not _CHECKSUM.fullmatch(value):
        raise ValueError(f"{field} is invalid")
    return value


def _number(value: object, *, field: str, positive: bool = False) -> float:
    if type(value) not in {int, float}:
        raise ValueError("market evidence row is invalid")
    result = float(value)
    if not math.isfinite(result) or (positive and result <= 0):
        raise ValueError("market evidence row is invalid")
    return result


def _decimal(value: object, *, field: str) -> Decimal:
    if not isinstance(value, Decimal) or not value.is_finite() or value <= 0:
        raise ValueError(f"{field} is invalid")
    return value.normalize()


@dataclass(frozen=True, slots=True)
class EvidenceRequest:
    provider: Literal["alpaca_sip", "alpaca_corporate_actions", "massive_corporate_actions"]
    kind: Literal["daily_bars", "splits", "dividends"]
    symbols: tuple[str, ...]
    start: date
    end: date
    feed: str | None
    timeframe: str | None
    adjustment: str | None
    checksum: str

    @classmethod
    def sip_daily_bars(cls, symbols: tuple[str, ...], start: date, end: date) -> EvidenceRequest:
        if type(start) is not date or type(end) is not date or start > end:
            raise ValueError("market evidence request is invalid")
        if not isinstance(symbols, tuple) or not symbols:
            raise ValueError("market evidence request is invalid")
        normalized = tuple(sorted({_symbol(symbol) for symbol in symbols}))
        value = {
            "provider": "alpaca_sip",
            "kind": "daily_bars",
            "symbols": list(normalized),
            "start": start.isoformat(),
            "end": end.isoformat(),
            "feed": "sip",
            "timeframe": "1Day",
            "adjustment": "raw",
        }
        return cls(
            provider="alpaca_sip",
            kind="daily_bars",
            symbols=normalized,
            start=start,
            end=end,
            feed="sip",
            timeframe="1Day",
            adjustment="raw",
            checksum=_checksum(value),
        )


@dataclass(frozen=True, slots=True)
class MarketEvidenceRow:
    session: date
    ticker: str
    open: float
    high: float
    low: float
    close: float
    volume: float
    trade_count: int
    vwap: float
    available_at: datetime
    checksum: str

    @classmethod
    def daily_bar(
        cls,
        *,
        session: date,
        ticker: str,
        open: object,
        high: object,
        low: object,
        close: object,
        volume: object,
        trade_count: object,
        vwap: object,
        available_at: datetime,
    ) -> MarketEvidenceRow:
        if type(session) is not date or type(trade_count) is not int or trade_count < 0:
            raise ValueError("market evidence row is invalid")
        normalized = _symbol(ticker)
        values = {
            "open": _number(open, field="open", positive=True),
            "high": _number(high, field="high", positive=True),
            "low": _number(low, field="low", positive=True),
            "close": _number(close, field="close", positive=True),
            "volume": _number(volume, field="volume"),
            "vwap": _number(vwap, field="vwap", positive=True),
        }
        if values["volume"] < 0:
            raise ValueError("market evidence row is invalid")
        if values["high"] < max(values["open"], values["low"], values["close"]):
            raise ValueError("market evidence row is invalid")
        if values["low"] > min(values["open"], values["high"], values["close"]):
            raise ValueError("market evidence row is invalid")
        observed = _aware(available_at)
        content = {
            "session": session.isoformat(),
            "ticker": normalized,
            **values,
            "trade_count": trade_count,
            "available_at": observed.isoformat(),
        }
        return cls(
            session=session,
            ticker=normalized,
            open=values["open"],
            high=values["high"],
            low=values["low"],
            close=values["close"],
            volume=values["volume"],
            trade_count=trade_count,
            vwap=values["vwap"],
            available_at=observed,
            checksum=_checksum(content),
        )


@dataclass(frozen=True, slots=True)
class EvidenceReceipt:
    id: str
    request_checksum: str
    page_checksums: tuple[str, ...]
    row_checksums: tuple[str, ...]
    received_at: datetime
    parser_version: str
    content_checksum: str

    @classmethod
    def create(
        cls,
        *,
        request: EvidenceRequest,
        page_checksums: tuple[str, ...],
        rows: tuple[MarketEvidenceRow, ...],
        received_at: datetime,
        parser_version: str,
    ) -> EvidenceReceipt:
        if not page_checksums or not rows or type(parser_version) is not str or not parser_version:
            raise ValueError("market evidence receipt is invalid")
        pages = tuple(_sha256(item, field="page checksum") for item in page_checksums)
        row_checksums = tuple(item.checksum for item in rows)
        observed = _aware(received_at)
        content = {
            "request_checksum": request.checksum,
            "page_checksums": list(pages),
            "row_checksums": list(row_checksums),
            "received_at": observed.isoformat(),
            "parser_version": parser_version,
        }
        content_checksum = _checksum(content)
        return cls(
            id=_checksum({"request": request.checksum, "content": content_checksum}),
            request_checksum=request.checksum,
            page_checksums=pages,
            row_checksums=row_checksums,
            received_at=observed,
            parser_version=parser_version,
            content_checksum=content_checksum,
        )


@dataclass(frozen=True, slots=True)
class CorporateActionRecord:
    provider: str
    provider_event_id: str
    ticker: str
    action_type: Literal["split", "dividend"]
    declaration_date: date
    effective_date: date
    ratio: Decimal | None
    cash: Decimal | None
    currency: str | None
    received_at: datetime
    receipt_id: str
    checksum: str

    @classmethod
    def split(
        cls,
        *,
        provider: str,
        provider_event_id: str,
        ticker: str,
        declaration_date: date,
        effective_date: date,
        ratio: Decimal,
        received_at: datetime,
        receipt_id: str,
    ) -> CorporateActionRecord:
        return cls._create(
            provider=provider,
            provider_event_id=provider_event_id,
            ticker=ticker,
            action_type="split",
            declaration_date=declaration_date,
            effective_date=effective_date,
            ratio=_decimal(ratio, field="split ratio"),
            cash=None,
            currency=None,
            received_at=received_at,
            receipt_id=receipt_id,
        )

    @classmethod
    def dividend(
        cls,
        *,
        provider: str,
        provider_event_id: str,
        ticker: str,
        declaration_date: date,
        effective_date: date,
        cash: Decimal,
        currency: str,
        received_at: datetime,
        receipt_id: str,
    ) -> CorporateActionRecord:
        if type(currency) is not str or not re.fullmatch(r"[A-Z]{3}", currency):
            raise ValueError("dividend currency is invalid")
        return cls._create(
            provider=provider,
            provider_event_id=provider_event_id,
            ticker=ticker,
            action_type="dividend",
            declaration_date=declaration_date,
            effective_date=effective_date,
            ratio=None,
            cash=_decimal(cash, field="dividend cash"),
            currency=currency,
            received_at=received_at,
            receipt_id=receipt_id,
        )

    @classmethod
    def _create(cls, **value: object) -> CorporateActionRecord:
        provider = value["provider"]
        event_id = value["provider_event_id"]
        declaration = value["declaration_date"]
        effective = value["effective_date"]
        if provider not in _PROVIDERS or type(event_id) is not str or not event_id.strip():
            raise ValueError("corporate action is invalid")
        if type(declaration) is not date or type(effective) is not date or declaration > effective:
            raise ValueError("corporate action is invalid")
        normalized = _symbol(value["ticker"])
        receipt = _sha256(value["receipt_id"], field="corporate action receipt")
        observed = _aware(value["received_at"])
        content = {
            "provider": provider,
            "provider_event_id": event_id.strip(),
            "ticker": normalized,
            "action_type": value["action_type"],
            "declaration_date": declaration.isoformat(),
            "effective_date": effective.isoformat(),
            "ratio": None if value["ratio"] is None else str(value["ratio"]),
            "cash": None if value["cash"] is None else str(value["cash"]),
            "currency": value["currency"],
            "received_at": observed.isoformat(),
            "receipt_id": receipt,
        }
        return cls(
            provider=provider,
            provider_event_id=event_id.strip(),
            ticker=normalized,
            action_type=value["action_type"],
            declaration_date=declaration,
            effective_date=effective,
            ratio=value["ratio"],
            cash=value["cash"],
            currency=value["currency"],
            received_at=observed,
            receipt_id=receipt,
            checksum=_checksum(content),
        )


@dataclass(frozen=True, slots=True)
class CorporateActionMatch:
    status: Literal["confirmed", "single_source", "conflict", "ambiguous", "late", "incomplete"]
    ticker: str
    action_type: Literal["split", "dividend"]
    effective_date: date
    ratio: Decimal | None
    cash: Decimal | None
    currency: str | None
    source_event_checksums: tuple[str, ...]
    checksum: str

    @classmethod
    def confirmed(
        cls, first: CorporateActionRecord, second: CorporateActionRecord
    ) -> CorporateActionMatch:
        if (
            first.provider == second.provider
            or first.ticker != second.ticker
            or first.action_type != second.action_type
            or first.effective_date != second.effective_date
            or first.ratio != second.ratio
            or first.cash != second.cash
            or first.currency != second.currency
        ):
            raise ValueError("corporate action match is invalid")
        sources = tuple(sorted((first.checksum, second.checksum)))
        content = {
            "status": "confirmed",
            "ticker": first.ticker,
            "action_type": first.action_type,
            "effective_date": first.effective_date.isoformat(),
            "ratio": None if first.ratio is None else str(first.ratio),
            "cash": None if first.cash is None else str(first.cash),
            "currency": first.currency,
            "source_event_checksums": list(sources),
        }
        return cls(
            status="confirmed",
            ticker=first.ticker,
            action_type=first.action_type,
            effective_date=first.effective_date,
            ratio=first.ratio,
            cash=first.cash,
            currency=first.currency,
            source_event_checksums=sources,
            checksum=_checksum(content),
        )
