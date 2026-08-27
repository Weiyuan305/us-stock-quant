from __future__ import annotations

import csv
import io
from datetime import UTC, date, datetime

import httpx
import pandas as pd

from us_stock_quant.infrastructure.provider_errors import ProviderError

_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv"
_MAX_BYTES = 2 * 1024 * 1024
_SERIES = {"DGS10": "10Y", "DGS3MO": "3M"}


class FredRateProvider:
    """Official Federal Reserve H.15 constant-maturity rate evidence."""

    def __init__(
        self,
        *,
        transport: httpx.BaseTransport | None = None,
        clock=lambda: datetime.now(UTC),  # type: ignore[no-untyped-def]
    ) -> None:
        self.transport = transport
        self.clock = clock

    def rates(self, year: int) -> pd.DataFrame:
        if type(year) is not int or not 1990 <= year <= 2100:
            raise ValueError("FRED rate year is invalid")
        start = date(year, 1, 1)
        end = date(year, 12, 31)
        rows: list[dict[str, object]] = []
        urls: list[str] = []
        try:
            with httpx.Client(
                timeout=30,
                follow_redirects=False,
                transport=self.transport,
            ) as client:
                for series, term in _SERIES.items():
                    response = client.get(
                        _URL,
                        params={
                            "id": series,
                            "cosd": start.isoformat(),
                            "coed": end.isoformat(),
                        },
                        headers={"Accept": "text/csv"},
                    )
                    if 300 <= response.status_code < 400:
                        raise ValueError("FRED redirect is forbidden")
                    response.raise_for_status()
                    if not response.content or len(response.content) > _MAX_BYTES:
                        raise ValueError("FRED response size is invalid")
                    observed = self.clock()
                    if observed.tzinfo is None or observed.utcoffset() is None:
                        raise ValueError("FRED capture time is invalid")
                    fetched_at = observed.astimezone(UTC)
                    urls.append(str(response.request.url))
                    rows.extend(
                        self._rows(
                            response.content,
                            series,
                            term,
                            start,
                            end,
                            fetched_at,
                        )
                    )
        except httpx.HTTPStatusError as error:
            status = error.response.status_code
            raise ProviderError(
                "FRED rate request failed",
                category="rate_limited" if status == 429 else "unavailable",
                retryable=status == 429 or status >= 500,
                status_code=status,
                provider="federal_reserve_fred",
                dataset="daily_rates",
            ) from error
        except httpx.HTTPError as error:
            raise ProviderError(
                "FRED rate request failed",
                category="network",
                retryable=True,
                provider="federal_reserve_fred",
                dataset="daily_rates",
            ) from error
        except (csv.Error, UnicodeDecodeError, ValueError, TypeError):
            raise ProviderError(
                "FRED rate response failed",
                category="schema_changed",
                retryable=False,
                provider="federal_reserve_fred",
                dataset="daily_rates",
            ) from None
        frame = pd.DataFrame(
            rows,
            columns=["observation_date", "term", "value", "provider", "fetched_at"],
        ).sort_values(["observation_date", "term"], ignore_index=True)
        if frame.empty or set(frame["term"]) != {"10Y", "3M"}:
            raise ProviderError(
                "FRED rate coverage is incomplete",
                retryable=True,
                provider="federal_reserve_fred",
                dataset="daily_rates",
            )
        frame.attrs["source_urls"] = urls
        return frame

    def _rows(
        self,
        content: bytes,
        series: str,
        term: str,
        start: date,
        end: date,
        fetched_at: datetime,
    ) -> list[dict[str, object]]:
        reader = csv.DictReader(io.StringIO(content.decode("utf-8-sig")), strict=True)
        if reader.fieldnames != ["observation_date", series]:
            raise ValueError("FRED response schema is invalid")
        rows: list[dict[str, object]] = []
        observed: set[date] = set()
        for raw in reader:
            if set(raw) != {"observation_date", series}:
                raise ValueError("FRED response row is invalid")
            session = date.fromisoformat(raw["observation_date"])
            if not start <= session <= end or session > fetched_at.date() or session in observed:
                raise ValueError("FRED response date is invalid")
            observed.add(session)
            value = raw[series]
            if value in {None, "", "."}:
                continue
            rate = float(value)
            if not 0 <= rate <= 25:
                raise ValueError("FRED rate is invalid")
            rows.append(
                {
                    "observation_date": session,
                    "term": term,
                    "value": rate,
                    "provider": "federal-reserve-fred",
                    "fetched_at": fetched_at,
                }
            )
        return rows


__all__ = ["FredRateProvider"]
