from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal
from xml.etree import ElementTree

import httpx
import pandas as pd

from us_stock_quant.infrastructure.provider_errors import ProviderError


@dataclass(frozen=True, slots=True)
class TreasuryRateCapture:
    frame: pd.DataFrame = field(repr=False, compare=False)
    provider: Literal["us_treasury"]
    raw_sha256: str
    source_urls: tuple[str, ...]
    received_at: datetime
    parser_version: str = "treasury-xml-v1"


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
            for source_field, term in cls.TERM_FIELDS.items():
                raw_value = values.get(source_field)
                if raw_value in (None, ""):
                    continue
                value = pd.to_numeric(raw_value, errors="coerce")
                if pd.notna(value) and 0 <= float(value) <= 25:
                    rows.append(
                        {"observation_date": observation_date, "term": term, "value": float(value)}
                    )
        return pd.DataFrame(rows, columns=["observation_date", "term", "value"])

    def capture(self, year: int) -> TreasuryRateCapture:
        if isinstance(year, bool) or type(year) is not int or not 1990 <= year <= 2100:
            raise ValueError("Treasury rate year is invalid")
        frames: list[pd.DataFrame] = []
        urls: list[str] = []
        raw_responses: list[bytes] = []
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
                    raw_responses.append(response.content)
                    frames.append(self.map_xml(response.text))
        except httpx.HTTPStatusError as error:
            status = error.response.status_code
            raise ProviderError(
                "Treasury rate request failed",
                category="rate_limited" if status == 429 else "provider_unavailable",
                retryable=status == 429 or status >= 500,
                status_code=status,
                provider="us_treasury",
                dataset="daily_rates",
            ) from error
        except (httpx.HTTPError, ElementTree.ParseError, TypeError, ValueError) as error:
            category = (
                "provider_unavailable" if isinstance(error, httpx.HTTPError) else "schema_changed"
            )
            raise ProviderError(
                "Treasury rate response failed",
                category=category,
                retryable=category == "provider_unavailable",
                provider="us_treasury",
                dataset="daily_rates",
            ) from error
        non_empty_frames = [frame for frame in frames if not frame.empty]
        result = (
            pd.concat(non_empty_frames, ignore_index=True)
            if non_empty_frames
            else pd.DataFrame(columns=["observation_date", "term", "value"])
        )
        conflicts = result.groupby(["observation_date", "term"])["value"].nunique()
        if conflicts.gt(1).any():
            raise ProviderError(
                "Treasury rate responses disagree",
                category="evidence_mismatch",
                retryable=False,
                provider="us_treasury",
                dataset="daily_rates",
            )
        result = result.drop_duplicates(["observation_date", "term"])
        if result.empty or set(result["term"]) != {"3M", "10Y"}:
            raise ProviderError(
                "Treasury rate term coverage is incomplete",
                category="point_in_time_incomplete",
                retryable=False,
                provider="us_treasury",
                dataset="daily_rates",
            )
        received_at = self.clock()
        if (
            type(received_at) is not datetime
            or received_at.tzinfo is None
            or received_at.utcoffset() is None
        ):
            raise ValueError("Treasury capture clock must be timezone-aware")
        received_at = received_at.astimezone(UTC)
        result["provider"] = "us_treasury"
        result["fetched_at"] = received_at
        result = result.sort_values(["observation_date", "term"]).reset_index(drop=True)
        digest = hashlib.sha256()
        for raw in raw_responses:
            digest.update(len(raw).to_bytes(8, "big"))
            digest.update(raw)
        return TreasuryRateCapture(
            frame=result,
            provider="us_treasury",
            raw_sha256=digest.hexdigest(),
            source_urls=tuple(urls),
            received_at=received_at,
        )

    def rates(self, year: int) -> pd.DataFrame:
        capture = self.capture(year)
        result = capture.frame.copy()
        result.attrs["source_urls"] = list(capture.source_urls)
        result.attrs["raw_sha256"] = capture.raw_sha256
        return result


__all__ = ["TreasuryRateCapture", "TreasuryRateProvider"]
