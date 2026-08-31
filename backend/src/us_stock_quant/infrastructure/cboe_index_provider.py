from __future__ import annotations

import csv
import io
from datetime import UTC, datetime

import httpx

from us_stock_quant.domain.calendar import TradingCalendar
from us_stock_quant.domain.market_evidence import EvidenceRequest, MarketEvidenceRow
from us_stock_quant.infrastructure.alpaca_sip_provider import (
    CapturedEvidence,
    CapturedPage,
    EvidenceProviderError,
)

_URL = "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv"
_MAX_BYTES = 2 * 1024 * 1024
_COLUMNS = ["DATE", "OPEN", "HIGH", "LOW", "CLOSE"]


class CboeVixEvidenceProvider:
    def __init__(
        self,
        *,
        transport: httpx.BaseTransport | None = None,
        clock=lambda: datetime.now(UTC),  # type: ignore[no-untyped-def]
    ) -> None:
        self._transport = transport
        self._clock = clock
        self._calendar = TradingCalendar()

    def __repr__(self) -> str:
        return "CboeVixEvidenceProvider(source='official-history')"

    def fetch(self, request: EvidenceRequest) -> CapturedEvidence:
        if request != EvidenceRequest.cboe_vix_daily_bars(request.start, request.end):
            raise ValueError("Cboe VIX evidence request policy is invalid")
        try:
            with httpx.Client(
                timeout=30,
                follow_redirects=False,
                transport=self._transport,
            ) as client:
                response = client.get(_URL, headers={"Accept": "text/csv"})
            if 300 <= response.status_code < 400:
                raise EvidenceProviderError("evidence_invalid_response", False)
            if response.status_code >= 400:
                self._raise_http(response.status_code)
            if not response.content or len(response.content) > _MAX_BYTES:
                raise ValueError("Cboe VIX response size is invalid")
            observed = self._clock()
            if observed.tzinfo is None or observed.utcoffset() is None:
                raise ValueError("Cboe VIX capture time is invalid")
            captured_at = observed.astimezone(UTC)
            rows = self._rows(response.content, request, captured_at)
            page = CapturedPage.from_bytes(1, response.content)
            return CapturedEvidence(
                request=request,
                pages=(page,),
                rows=rows,
                received_at=captured_at,
                parser_version="cboe-vix-history-v1",
            )
        except EvidenceProviderError as error:
            raise error.for_source("cboe_indices", "us_index_daily_bars") from error
        except httpx.HTTPError as error:
            raise EvidenceProviderError(
                "evidence_provider_unavailable",
                True,
                provider="cboe_indices",
                dataset="us_index_daily_bars",
            ) from error
        except (csv.Error, UnicodeDecodeError, ValueError, TypeError, KeyError):
            raise EvidenceProviderError(
                "evidence_invalid_response",
                False,
                provider="cboe_indices",
                dataset="us_index_daily_bars",
            ) from None

    def _rows(
        self,
        content: bytes,
        request: EvidenceRequest,
        captured_at: datetime,
    ) -> tuple[MarketEvidenceRow, ...]:
        reader = csv.DictReader(io.StringIO(content.decode("utf-8-sig")), strict=True)
        if reader.fieldnames != _COLUMNS:
            raise ValueError("Cboe VIX response schema is invalid")
        rows: list[MarketEvidenceRow] = []
        observed_sessions = set()
        for raw in reader:
            if set(raw) != set(_COLUMNS) or any(value is None for value in raw.values()):
                raise ValueError("Cboe VIX response row is invalid")
            session = datetime.strptime(raw["DATE"], "%m/%d/%Y").date()
            if not request.start <= session <= request.end:
                continue
            if session in observed_sessions or not self._calendar.is_session(session):
                raise ValueError("Cboe VIX session is invalid")
            observed_sessions.add(session)
            close = float(raw["CLOSE"])
            rows.append(
                MarketEvidenceRow.daily_bar(
                    session=session,
                    ticker="I:VIX",
                    open=float(raw["OPEN"]),
                    high=float(raw["HIGH"]),
                    low=float(raw["LOW"]),
                    close=close,
                    volume=0.0,
                    trade_count=0,
                    vwap=close,
                    available_at=captured_at,
                )
            )
        if not rows:
            raise ValueError("Cboe VIX response has no requested sessions")
        return tuple(sorted(rows, key=lambda row: row.session))

    @staticmethod
    def _raise_http(status: int) -> None:
        if status == 429:
            raise EvidenceProviderError("evidence_rate_limited", True)
        if status >= 500:
            raise EvidenceProviderError("evidence_provider_unavailable", True)
        raise EvidenceProviderError("evidence_invalid_response", False)


__all__ = ["CboeVixEvidenceProvider"]
