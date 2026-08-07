from __future__ import annotations

from datetime import UTC, datetime
from xml.etree import ElementTree

import httpx
import pandas as pd

from us_stock_quant.infrastructure.provider_errors import ProviderError


class TreasuryRateProvider:
    BASE_URL = (
        "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/pages/xml"
    )
    DATASETS = ("daily_treasury_bill_rates", "daily_treasury_yield_curve")
    TERM_FIELDS = {
        "BC_3MONTH": "3M",
        "AVG_INDEXX": "3M",
        "BC_10YEAR": "10Y",
    }

    def __init__(
        self,
        *,
        transport: httpx.BaseTransport | None = None,
        clock=lambda: datetime.now(UTC),
    ) -> None:
        self.transport = transport
        self.clock = clock

    @classmethod
    def map_xml(cls, text: str) -> pd.DataFrame:
        root = ElementTree.fromstring(text)
        rows: list[dict[str, object]] = []
        for properties in root.findall(".//{*}properties"):
            values = {child.tag.rsplit("}", 1)[-1]: child.text for child in properties}
            raw_date = values.get("NEW_DATE") or values.get("INDEX_DATE")
            if not raw_date:
                continue
            observation_date = pd.Timestamp(raw_date).date()
            for field, term in cls.TERM_FIELDS.items():
                raw_value = values.get(field)
                if raw_value in (None, ""):
                    continue
                value = pd.to_numeric(raw_value, errors="coerce")
                if pd.notna(value) and 0 <= float(value) <= 25:
                    rows.append(
                        {"observation_date": observation_date, "term": term, "value": float(value)}
                    )
        return pd.DataFrame(rows, columns=["observation_date", "term", "value"])

    def rates(self, year: int) -> pd.DataFrame:
        frames: list[pd.DataFrame] = []
        urls: list[str] = []
        try:
            with httpx.Client(
                timeout=30, follow_redirects=True, transport=self.transport
            ) as client:
                for dataset in self.DATASETS:
                    response = client.get(
                        self.BASE_URL,
                        params={"data": dataset, "field_tdr_date_value": str(year)},
                    )
                    response.raise_for_status()
                    urls.append(str(response.request.url))
                    frames.append(self.map_xml(response.text))
        except httpx.HTTPStatusError as error:
            status = error.response.status_code
            raise ProviderError(
                "Treasury rate request failed",
                category="rate_limited" if status == 429 else "unavailable",
                retryable=status >= 429,
                status_code=status,
            ) from error
        except (httpx.HTTPError, ElementTree.ParseError) as error:
            category = "network" if isinstance(error, httpx.HTTPError) else "schema_changed"
            raise ProviderError(
                "Treasury rate response failed", category=category, retryable=category == "network"
            ) from error
        result = pd.concat(frames, ignore_index=True).drop_duplicates(["observation_date", "term"])
        result["provider"] = "us-treasury"
        result["fetched_at"] = self.clock()
        result = result.sort_values(["observation_date", "term"]).reset_index(drop=True)
        result.attrs["source_urls"] = urls
        return result
