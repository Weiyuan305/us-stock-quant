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
_TICKER = re.compile(r"^(?:I:)?[A-Z0-9-]{1,16}$")
_PROVIDERS = frozenset(
    {
        "alpaca_sip",
        "massive_bars",
        "cboe_indices",
        "alpaca_corporate_actions",
        "massive_corporate_actions",
    }
)
LEGACY_CORPORATE_ACTION_SOURCE = "alpaca-massive-corporate-actions-v1"
FORMAL_CORPORATE_ACTION_SOURCE = "alpaca-twelve-corporate-actions-v2"
DUAL_SOURCE_CORPORATE_ACTION_SOURCE = "alpaca-massive-twelve-corporate-actions-v3"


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


def _equity_symbol(value: object) -> str:
    normalized = _symbol(value)
    if normalized.startswith("I:"):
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
    provider: Literal[
        "alpaca_sip",
        "massive_bars",
        "cboe_indices",
        "alpaca_corporate_actions",
        "massive_corporate_actions",
    ]
    kind: Literal["daily_bars", "splits", "dividends", "corporate_actions"]
    symbols: tuple[str, ...]
    start: date
    end: date
    feed: str | None
    timeframe: str | None
    adjustment: str | None
    checksum: str

    @classmethod
    def sip_daily_bars(
        cls,
        symbols: tuple[str, ...],
        start: date,
        end: date,
        *,
        adjustment: Literal["raw", "all"] = "raw",
    ) -> EvidenceRequest:
        if (
            type(start) is not date
            or type(end) is not date
            or start > end
            or adjustment not in {"raw", "all"}
        ):
            raise ValueError("market evidence request is invalid")
        if not isinstance(symbols, tuple) or not symbols:
            raise ValueError("market evidence request is invalid")
        normalized = tuple(sorted({_equity_symbol(symbol) for symbol in symbols}))
        value = {
            "provider": "alpaca_sip",
            "kind": "daily_bars",
            "symbols": list(normalized),
            "start": start.isoformat(),
            "end": end.isoformat(),
            "feed": "sip",
            "timeframe": "1Day",
            "adjustment": adjustment,
        }
        return cls(
            provider="alpaca_sip",
            kind="daily_bars",
            symbols=normalized,
            start=start,
            end=end,
            feed="sip",
            timeframe="1Day",
            adjustment=adjustment,
            checksum=_checksum(value),
        )

    @classmethod
    def massive_daily_bars(
        cls,
        symbols: tuple[str, ...],
        start: date,
        end: date,
    ) -> EvidenceRequest:
        if type(start) is not date or type(end) is not date or start > end:
            raise ValueError("market evidence request is invalid")
        if not isinstance(symbols, tuple) or not symbols:
            raise ValueError("market evidence request is invalid")
        normalized = tuple(sorted({_symbol(symbol) for symbol in symbols}))
        value = {
            "provider": "massive_bars",
            "kind": "daily_bars",
            "symbols": list(normalized),
            "start": start.isoformat(),
            "end": end.isoformat(),
            "feed": "massive",
            "timeframe": "1Day",
            "adjustment": "raw",
        }
        return cls(
            provider="massive_bars",
            kind="daily_bars",
            symbols=normalized,
            start=start,
            end=end,
            feed="massive",
            timeframe="1Day",
            adjustment="raw",
            checksum=_checksum(value),
        )

    @classmethod
    def cboe_vix_daily_bars(cls, start: date, end: date) -> EvidenceRequest:
        if type(start) is not date or type(end) is not date or start > end:
            raise ValueError("market evidence request is invalid")
        value = {
            "provider": "cboe_indices",
            "kind": "daily_bars",
            "symbols": ["I:VIX"],
            "start": start.isoformat(),
            "end": end.isoformat(),
            "feed": "cboe_official_history",
            "timeframe": "1Day",
            "adjustment": "raw",
        }
        return cls(
            provider="cboe_indices",
            kind="daily_bars",
            symbols=("I:VIX",),
            start=start,
            end=end,
            feed="cboe_official_history",
            timeframe="1Day",
            adjustment="raw",
            checksum=_checksum(value),
        )

    @classmethod
    def corporate_actions(
        cls,
        provider: Literal["alpaca_corporate_actions", "massive_corporate_actions"],
        symbols: tuple[str, ...],
        start: date,
        end: date,
    ) -> EvidenceRequest:
        if provider not in {"alpaca_corporate_actions", "massive_corporate_actions"}:
            raise ValueError("market evidence request is invalid")
        if type(start) is not date or type(end) is not date or start > end:
            raise ValueError("market evidence request is invalid")
        if not isinstance(symbols, tuple) or not symbols:
            raise ValueError("market evidence request is invalid")
        normalized = tuple(sorted({_equity_symbol(symbol) for symbol in symbols}))
        value = {
            "provider": provider,
            "kind": "corporate_actions",
            "symbols": list(normalized),
            "start": start.isoformat(),
            "end": end.isoformat(),
            "feed": None,
            "timeframe": None,
            "adjustment": None,
        }
        return cls(
            provider=provider,
            kind="corporate_actions",
            symbols=normalized,
            start=start,
            end=end,
            feed=None,
            timeframe=None,
            adjustment=None,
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
class AuthoritativeMarketBar:
    session: date
    ticker: str
    open: float
    high: float
    low: float
    close: float
    adjustment_factor: float
    adjusted_open: float
    adjusted_high: float
    adjusted_low: float
    adjusted_close: float
    volume: float
    trade_count: int
    vwap: float
    available_at: datetime
    receipt_id: str
    action_checksum: str
    row_checksum: str

    @classmethod
    def create(
        cls,
        *,
        row: MarketEvidenceRow,
        receipt_id: str,
        adjustment_factor: Decimal,
        action_checksum: str,
    ) -> AuthoritativeMarketBar:
        if not isinstance(row, MarketEvidenceRow):
            raise ValueError("authoritative market row is invalid")
        receipt = _sha256(receipt_id, field="market evidence receipt")
        action = _sha256(action_checksum, field="corporate action checksum")
        factor = _decimal(adjustment_factor, field="market adjustment factor")

        def adjusted(value: float) -> float:
            result = float(Decimal(str(value)) * factor)
            if not math.isfinite(result) or result <= 0:
                raise ValueError("authoritative market row is invalid")
            return result

        values = {
            "adjusted_open": adjusted(row.open),
            "adjusted_high": adjusted(row.high),
            "adjusted_low": adjusted(row.low),
            "adjusted_close": adjusted(row.close),
        }
        content = {
            "raw_row_checksum": row.checksum,
            "receipt_id": receipt,
            "adjustment_factor": str(factor),
            **values,
            "action_checksum": action,
        }
        return cls(
            session=row.session,
            ticker=row.ticker,
            open=row.open,
            high=row.high,
            low=row.low,
            close=row.close,
            adjustment_factor=float(factor),
            adjusted_open=values["adjusted_open"],
            adjusted_high=values["adjusted_high"],
            adjusted_low=values["adjusted_low"],
            adjusted_close=values["adjusted_close"],
            volume=row.volume,
            trade_count=row.trade_count,
            vwap=row.vwap,
            available_at=row.available_at,
            receipt_id=receipt,
            action_checksum=action,
            row_checksum=_checksum(content),
        )

    @classmethod
    def from_adjusted_view(
        cls,
        *,
        raw_row: MarketEvidenceRow,
        adjusted_row: MarketEvidenceRow,
        raw_receipt_id: str,
        adjusted_receipt_id: str,
    ) -> AuthoritativeMarketBar:
        """Bind one raw SIP bar to Alpaca's separately receipted `adjustment=all` view."""
        if (
            not isinstance(raw_row, MarketEvidenceRow)
            or not isinstance(adjusted_row, MarketEvidenceRow)
            or (raw_row.ticker, raw_row.session) != (adjusted_row.ticker, adjusted_row.session)
            or raw_row.available_at != adjusted_row.available_at
        ):
            raise ValueError("authoritative adjusted market row is invalid")
        raw_receipt = _sha256(raw_receipt_id, field="market evidence receipt")
        adjusted_receipt = _sha256(
            adjusted_receipt_id,
            field="adjusted market evidence receipt",
        )
        if raw_receipt == adjusted_receipt:
            raise ValueError("authoritative adjusted market row is invalid")
        factor = Decimal(str(adjusted_row.close)) / Decimal(str(raw_row.close))
        factor = _decimal(factor, field="market adjustment factor")
        adjusted_values = {
            "adjusted_open": adjusted_row.open,
            "adjusted_high": adjusted_row.high,
            "adjusted_low": adjusted_row.low,
            "adjusted_close": adjusted_row.close,
        }
        for field in ("open", "high", "low", "close"):
            expected = float(Decimal(str(getattr(raw_row, field))) * factor)
            actual = float(getattr(adjusted_row, field))
            tolerance = max(0.02, abs(actual) * 0.0001)
            if not math.isfinite(expected) or abs(actual - expected) > tolerance:
                raise ValueError("authoritative adjusted market row is inconsistent")
        adjustment_evidence_checksum = _checksum(
            {
                "provider": "alpaca_sip",
                "adjustment": "all",
                "receipt_id": adjusted_receipt,
                "row_checksum": adjusted_row.checksum,
            }
        )
        content = {
            "raw_row_checksum": raw_row.checksum,
            "adjusted_row_checksum": adjusted_row.checksum,
            "receipt_id": raw_receipt,
            "adjusted_receipt_id": adjusted_receipt,
            "adjustment_factor": str(factor),
            **adjusted_values,
            "action_checksum": adjustment_evidence_checksum,
        }
        return cls(
            session=raw_row.session,
            ticker=raw_row.ticker,
            open=raw_row.open,
            high=raw_row.high,
            low=raw_row.low,
            close=raw_row.close,
            adjustment_factor=float(factor),
            **adjusted_values,
            volume=raw_row.volume,
            trade_count=raw_row.trade_count,
            vwap=raw_row.vwap,
            available_at=raw_row.available_at,
            receipt_id=raw_receipt,
            action_checksum=adjustment_evidence_checksum,
            row_checksum=_checksum(content),
        )

    def to_record(self) -> dict[str, object]:
        return {
            "session": self.session,
            "ticker": self.ticker,
            "open": self.open,
            "high": self.high,
            "low": self.low,
            "close": self.close,
            "adjustment_factor": self.adjustment_factor,
            "adjusted_open": self.adjusted_open,
            "adjusted_high": self.adjusted_high,
            "adjusted_low": self.adjusted_low,
            "adjusted_close": self.adjusted_close,
            "volume": self.volume,
            "trade_count": self.trade_count,
            "vwap": self.vwap,
            "available_at": self.available_at,
            "receipt_id": self.receipt_id,
            "action_checksum": self.action_checksum,
            "row_checksum": self.row_checksum,
        }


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

    @classmethod
    def create_pages(
        cls,
        *,
        request: EvidenceRequest,
        page_checksums: tuple[str, ...],
        received_at: datetime,
        parser_version: str,
    ) -> EvidenceReceipt:
        if not page_checksums or type(parser_version) is not str or not parser_version:
            raise ValueError("market evidence receipt is invalid")
        pages = tuple(_sha256(item, field="page checksum") for item in page_checksums)
        observed = _aware(received_at)
        content = {
            "request_checksum": request.checksum,
            "page_checksums": list(pages),
            "row_checksums": [],
            "received_at": observed.isoformat(),
            "parser_version": parser_version,
        }
        content_checksum = _checksum(content)
        return cls(
            id=_checksum({"request": request.checksum, "content": content_checksum}),
            request_checksum=request.checksum,
            page_checksums=pages,
            row_checksums=(),
            received_at=observed,
            parser_version=parser_version,
            content_checksum=content_checksum,
        )


@dataclass(frozen=True, slots=True)
class CorporateActionCandidate:
    provider: Literal["alpaca_corporate_actions", "massive_corporate_actions"]
    provider_event_id: str
    ticker: str
    action_type: Literal["split", "dividend"]
    declaration_date: date | None
    effective_date: date
    record_date: date | None
    payable_date: date | None
    ratio: Decimal | None
    cash: Decimal | None
    currency: str | None
    received_at: datetime
    checksum: str

    @classmethod
    def create(
        cls,
        *,
        provider: str,
        provider_event_id: str,
        ticker: str,
        action_type: str,
        declaration_date: date | None,
        effective_date: date,
        record_date: date | None,
        payable_date: date | None,
        ratio: Decimal | None,
        cash: Decimal | None,
        currency: str | None,
        received_at: datetime,
    ) -> CorporateActionCandidate:
        if provider not in {"alpaca_corporate_actions", "massive_corporate_actions"}:
            raise ValueError("corporate action candidate is invalid")
        if (
            type(provider_event_id) is not str
            or not provider_event_id.strip()
            or len(provider_event_id) > 128
            or any(token in provider_event_id.lower() for token in ("secret", "token", "key="))
            or action_type not in {"split", "dividend"}
        ):
            raise ValueError("corporate action candidate is invalid")
        if (
            (declaration_date is not None and type(declaration_date) is not date)
            or type(effective_date) is not date
            or (record_date is not None and type(record_date) is not date)
            or (payable_date is not None and type(payable_date) is not date)
        ):
            raise ValueError("corporate action candidate is invalid")
        normalized = _symbol(ticker)
        if action_type == "split":
            normalized_ratio = _decimal(ratio, field="split ratio")
            if cash is not None or currency is not None:
                raise ValueError("corporate action candidate is invalid")
            normalized_cash = None
            normalized_currency = None
        else:
            normalized_cash = _decimal(cash, field="dividend cash")
            if ratio is not None or (
                currency is not None
                and (type(currency) is not str or not re.fullmatch(r"[A-Z]{3}", currency))
            ):
                raise ValueError("corporate action candidate is invalid")
            normalized_ratio = None
            normalized_currency = currency
        observed = _aware(received_at)
        if declaration_date is not None and declaration_date > observed.date():
            raise ValueError("corporate action candidate is invalid")
        content = {
            "provider": provider,
            "provider_event_id": provider_event_id.strip(),
            "ticker": normalized,
            "action_type": action_type,
            "declaration_date": (
                None if declaration_date is None else declaration_date.isoformat()
            ),
            "effective_date": effective_date.isoformat(),
            "record_date": None if record_date is None else record_date.isoformat(),
            "payable_date": None if payable_date is None else payable_date.isoformat(),
            "ratio": None if normalized_ratio is None else str(normalized_ratio),
            "cash": None if normalized_cash is None else str(normalized_cash),
            "currency": normalized_currency,
            "received_at": observed.isoformat(),
        }
        return cls(
            provider=provider,
            provider_event_id=provider_event_id.strip(),
            ticker=normalized,
            action_type=action_type,
            declaration_date=declaration_date,
            effective_date=effective_date,
            record_date=record_date,
            payable_date=payable_date,
            ratio=normalized_ratio,
            cash=normalized_cash,
            currency=normalized_currency,
            received_at=observed,
            checksum=_checksum(content),
        )


@dataclass(frozen=True, slots=True)
class SplitAdjustmentCheck:
    ticker: str
    effective_date: date
    ratio: Decimal
    raw_receipt_id: str
    adjusted_receipt_id: str
    observed_at: datetime
    checksum: str

    @classmethod
    def create(
        cls,
        *,
        ticker: str,
        effective_date: date,
        ratio: Decimal,
        raw_receipt_id: str,
        adjusted_receipt_id: str,
        observed_at: datetime,
    ) -> SplitAdjustmentCheck:
        normalized = _equity_symbol(ticker)
        if type(effective_date) is not date:
            raise ValueError("split adjustment check is invalid")
        normalized_ratio = _decimal(ratio, field="split adjustment ratio")
        raw_receipt = _sha256(raw_receipt_id, field="raw split adjustment receipt")
        adjusted_receipt = _sha256(adjusted_receipt_id, field="adjusted split adjustment receipt")
        if raw_receipt == adjusted_receipt:
            raise ValueError("split adjustment check is invalid")
        observed = _aware(observed_at)
        content = {
            "ticker": normalized,
            "effective_date": effective_date.isoformat(),
            "ratio": str(normalized_ratio),
            "raw_receipt_id": raw_receipt,
            "adjusted_receipt_id": adjusted_receipt,
            "observed_at": observed.isoformat(),
        }
        return cls(
            ticker=normalized,
            effective_date=effective_date,
            ratio=normalized_ratio,
            raw_receipt_id=raw_receipt,
            adjusted_receipt_id=adjusted_receipt,
            observed_at=observed,
            checksum=_checksum(content),
        )


@dataclass(frozen=True, slots=True)
class CorporateActionSupport:
    provider: Literal["sec_edgar", "nasdaq_trader"]
    ticker: str
    action_type: Literal["split", "dividend"]
    effective_date: date | None
    evidence_id: str
    available_at: datetime
    checksum: str

    @classmethod
    def create(
        cls,
        *,
        provider: str,
        ticker: str,
        action_type: str,
        effective_date: date | None,
        evidence_id: str,
        available_at: datetime,
    ) -> CorporateActionSupport:
        if provider not in {"sec_edgar", "nasdaq_trader"} or action_type not in {
            "split",
            "dividend",
        }:
            raise ValueError("corporate action support is invalid")
        if effective_date is not None and type(effective_date) is not date:
            raise ValueError("corporate action support is invalid")
        normalized = _equity_symbol(ticker)
        evidence = _sha256(evidence_id, field="corporate action support evidence")
        observed = _aware(available_at)
        content = {
            "provider": provider,
            "ticker": normalized,
            "action_type": action_type,
            "effective_date": (None if effective_date is None else effective_date.isoformat()),
            "evidence_id": evidence,
            "available_at": observed.isoformat(),
        }
        return cls(
            provider=provider,  # type: ignore[arg-type]
            ticker=normalized,
            action_type=action_type,  # type: ignore[arg-type]
            effective_date=effective_date,
            evidence_id=evidence,
            available_at=observed,
            checksum=_checksum(content),
        )


@dataclass(frozen=True, slots=True)
class CorporateActionRecord:
    provider: str
    provider_event_id: str
    ticker: str
    action_type: Literal["split", "dividend"]
    declaration_date: date | None
    effective_date: date
    record_date: date | None
    payable_date: date | None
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
        declaration_date: date | None,
        effective_date: date,
        record_date: date | None,
        payable_date: date | None,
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
            record_date=record_date,
            payable_date=payable_date,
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
        declaration_date: date | None,
        effective_date: date,
        record_date: date | None,
        payable_date: date | None,
        cash: Decimal,
        currency: str | None,
        received_at: datetime,
        receipt_id: str,
    ) -> CorporateActionRecord:
        if currency is not None and (
            type(currency) is not str or not re.fullmatch(r"[A-Z]{3}", currency)
        ):
            raise ValueError("dividend currency is invalid")
        return cls._create(
            provider=provider,
            provider_event_id=provider_event_id,
            ticker=ticker,
            action_type="dividend",
            declaration_date=declaration_date,
            effective_date=effective_date,
            record_date=record_date,
            payable_date=payable_date,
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
        record = value["record_date"]
        payable = value["payable_date"]
        if provider not in _PROVIDERS or type(event_id) is not str or not event_id.strip():
            raise ValueError("corporate action is invalid")
        action_type = value["action_type"]
        if (
            (declaration is not None and type(declaration) is not date)
            or type(effective) is not date
            or (record is not None and type(record) is not date)
            or (payable is not None and type(payable) is not date)
        ):
            raise ValueError("corporate action is invalid")
        normalized = _symbol(value["ticker"])
        receipt = _sha256(value["receipt_id"], field="corporate action receipt")
        observed = _aware(value["received_at"])
        if declaration is not None and declaration > observed.date():
            raise ValueError("corporate action is invalid")
        content = {
            "provider": provider,
            "provider_event_id": event_id.strip(),
            "ticker": normalized,
            "action_type": action_type,
            "declaration_date": None if declaration is None else declaration.isoformat(),
            "effective_date": effective.isoformat(),
            "record_date": None if record is None else record.isoformat(),
            "payable_date": None if payable is None else payable.isoformat(),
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
            action_type=action_type,
            declaration_date=declaration,
            effective_date=effective,
            record_date=record,
            payable_date=payable,
            ratio=value["ratio"],
            cash=value["cash"],
            currency=value["currency"],
            received_at=observed,
            receipt_id=receipt,
            checksum=_checksum(content),
        )

    @classmethod
    def from_candidate(
        cls, candidate: CorporateActionCandidate, *, receipt_id: str
    ) -> CorporateActionRecord:
        if not isinstance(candidate, CorporateActionCandidate):
            raise ValueError("corporate action candidate is invalid")
        common = {
            "provider": candidate.provider,
            "provider_event_id": candidate.provider_event_id,
            "ticker": candidate.ticker,
            "declaration_date": candidate.declaration_date,
            "effective_date": candidate.effective_date,
            "record_date": candidate.record_date,
            "payable_date": candidate.payable_date,
            "received_at": candidate.received_at,
            "receipt_id": receipt_id,
        }
        if candidate.action_type == "split":
            assert candidate.ratio is not None
            return cls.split(ratio=candidate.ratio, **common)
        assert candidate.cash is not None
        return cls.dividend(cash=candidate.cash, currency=candidate.currency, **common)


@dataclass(frozen=True, slots=True)
class CorporateActionMatch:
    status: Literal[
        "confirmed",
        "confirmed_primary",
        "single_source",
        "conflict",
        "ambiguous",
        "late",
        "incomplete",
    ]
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
            or first.record_date != second.record_date
            or first.payable_date != second.payable_date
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

    @classmethod
    def confirmed_dividend(
        cls,
        alpaca: CorporateActionRecord,
        massive: CorporateActionRecord,
    ) -> CorporateActionMatch:
        """Confirm one cash distribution against an independent USD source."""
        if (
            not isinstance(alpaca, CorporateActionRecord)
            or not isinstance(massive, CorporateActionRecord)
            or alpaca.provider != "alpaca_corporate_actions"
            or massive.provider != "massive_corporate_actions"
            or alpaca.action_type != "dividend"
            or massive.action_type != "dividend"
            or alpaca.ticker != massive.ticker
            or alpaca.effective_date != massive.effective_date
            or alpaca.cash is None
            or alpaca.cash != massive.cash
            or alpaca.currency not in {None, "USD"}
            or massive.currency != "USD"
        ):
            raise ValueError("corporate action match is invalid")
        sources = tuple(sorted((alpaca.checksum, massive.checksum)))
        content = {
            "status": "confirmed",
            "ticker": alpaca.ticker,
            "action_type": "dividend",
            "effective_date": alpaca.effective_date.isoformat(),
            "ratio": None,
            "cash": str(alpaca.cash),
            "currency": "USD",
            "source_event_checksums": list(sources),
        }
        return cls(
            status="confirmed",
            ticker=alpaca.ticker,
            action_type="dividend",
            effective_date=alpaca.effective_date,
            ratio=None,
            cash=alpaca.cash,
            currency="USD",
            source_event_checksums=sources,
            checksum=_checksum(content),
        )

    @classmethod
    def from_primary(
        cls,
        *,
        status: Literal[
            "confirmed",
            "confirmed_primary",
            "single_source",
            "conflict",
            "ambiguous",
            "late",
            "incomplete",
        ],
        record: CorporateActionRecord,
        supporting_checksums: tuple[str, ...] = (),
    ) -> CorporateActionMatch:
        if not isinstance(record, CorporateActionRecord) or status not in {
            "confirmed",
            "confirmed_primary",
            "single_source",
            "conflict",
            "ambiguous",
            "late",
            "incomplete",
        }:
            raise ValueError("corporate action match is invalid")
        support = tuple(
            sorted(
                {
                    _sha256(item, field="corporate action support checksum")
                    for item in supporting_checksums
                }
            )
        )
        sources = tuple(sorted({record.checksum, *support}))
        content = {
            "status": status,
            "ticker": record.ticker,
            "action_type": record.action_type,
            "effective_date": record.effective_date.isoformat(),
            "ratio": None if record.ratio is None else str(record.ratio),
            "cash": None if record.cash is None else str(record.cash),
            "currency": record.currency,
            "source_event_checksums": list(sources),
        }
        return cls(
            status=status,
            ticker=record.ticker,
            action_type=record.action_type,
            effective_date=record.effective_date,
            ratio=record.ratio,
            cash=record.cash,
            currency=record.currency,
            source_event_checksums=sources,
            checksum=_checksum(content),
        )

    @classmethod
    def create(
        cls,
        status: Literal[
            "confirmed", "single_source", "conflict", "ambiguous", "late", "incomplete"
        ],
        records: tuple[CorporateActionRecord, ...],
    ) -> CorporateActionMatch:
        if not records or not isinstance(records, tuple):
            raise ValueError("corporate action match is invalid")
        first = records[0]
        if any(
            not isinstance(item, CorporateActionRecord)
            or item.ticker != first.ticker
            or item.action_type != first.action_type
            or item.effective_date != first.effective_date
            for item in records
        ):
            raise ValueError("corporate action match is invalid")
        if status == "confirmed":
            if len(records) != 2:
                raise ValueError("corporate action match is invalid")
            return cls.confirmed(records[0], records[1])
        if status not in {"single_source", "conflict", "ambiguous", "late", "incomplete"}:
            raise ValueError("corporate action match is invalid")
        exact = all(
            (
                item.declaration_date,
                item.record_date,
                item.payable_date,
                item.ratio,
                item.cash,
                item.currency,
            )
            == (
                first.declaration_date,
                first.record_date,
                first.payable_date,
                first.ratio,
                first.cash,
                first.currency,
            )
            for item in records
        )
        ratio = first.ratio if exact else None
        cash = first.cash if exact else None
        currency = first.currency if exact else None
        sources = tuple(sorted(item.checksum for item in records))
        content = {
            "status": status,
            "ticker": first.ticker,
            "action_type": first.action_type,
            "effective_date": first.effective_date.isoformat(),
            "ratio": None if ratio is None else str(ratio),
            "cash": None if cash is None else str(cash),
            "currency": currency,
            "source_event_checksums": list(sources),
        }
        return cls(
            status=status,
            ticker=first.ticker,
            action_type=first.action_type,
            effective_date=first.effective_date,
            ratio=ratio,
            cash=cash,
            currency=currency,
            source_event_checksums=sources,
            checksum=_checksum(content),
        )
