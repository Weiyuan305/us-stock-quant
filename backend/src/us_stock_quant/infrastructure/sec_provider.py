from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from datetime import time as dt_time
from typing import Any, Literal
from zoneinfo import ZoneInfo

import httpx
import pandas as pd

from us_stock_quant.domain.fundamentals import FinancialFact, compute_company_fundamentals
from us_stock_quant.infrastructure.provider_errors import ProviderError

_MAX_RESPONSE_BYTES = 16 * 1024 * 1024
_MATERIALIZED_FACT_TAGS_BY_TAXONOMY = {
    "us-gaap": frozenset(
        {
            "Assets",
            "CommonStockSharesOutstanding",
            "LongTermDebtAndCapitalLeaseObligations",
            "LongTermDebtAndCapitalLeaseObligationsCurrent",
            "LongTermDebtAndFinanceLeaseObligationsCurrent",
            "LongTermDebtAndFinanceLeaseObligationsNoncurrent",
            "LongTermDebtCurrent",
            "LongTermDebtNoncurrent",
            "NetCashProvidedByUsedInOperatingActivities",
            "NetIncomeLoss",
            "PaymentsToAcquirePropertyPlantAndEquipment",
            "ProfitLoss",
            "RevenueFromContractWithCustomerExcludingAssessedTax",
            "Revenues",
            "SalesRevenueNet",
            "StockholdersEquity",
            "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
        }
    ),
    "dei": frozenset({"EntityCommonStockSharesOutstanding"}),
}


def _aware(value: datetime, name: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")
    return value.astimezone(UTC)


def _canonical_cik(value: object) -> int | None:
    if type(value) is int:
        return value if value > 0 else None
    if type(value) is str and 1 <= len(value) <= 10 and value.isascii() and value.isdigit():
        parsed = int(value)
        return parsed if parsed > 0 else None
    return None


def _json_value(value: object) -> object:
    if value is None or isinstance(value, (str, int, bool)):
        return value
    if isinstance(value, float):
        if pd.isna(value):
            return None
        return value
    if isinstance(value, (date, datetime, pd.Timestamp)):
        return value.isoformat()
    if pd.isna(value):
        return None
    item = getattr(value, "item", None)
    return _json_value(item()) if callable(item) else str(value)


def _frame_checksum(frame: pd.DataFrame) -> str:
    value = {
        "columns": list(frame.columns),
        "rows": [
            [_json_value(value) for value in row]
            for row in frame.itertuples(index=False, name=None)
        ],
    }
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()


@dataclass(frozen=True, slots=True)
class SecEvidencePage:
    kind: Literal["ticker_map", "company_facts"]
    cik: int | None
    content: bytes
    sha256: str
    received_at: datetime

    @classmethod
    def create(
        cls,
        kind: Literal["ticker_map", "company_facts"],
        cik: int | None,
        content: bytes,
        received_at: datetime,
    ) -> SecEvidencePage:
        if (
            kind not in {"ticker_map", "company_facts"}
            or (kind == "ticker_map" and cik is not None)
            or (kind == "company_facts" and (type(cik) is not int or cik <= 0))
            or type(content) is not bytes
            or not content
        ):
            raise ValueError("SEC evidence page is invalid")
        return cls(
            kind,
            cik,
            content,
            hashlib.sha256(content).hexdigest(),
            _aware(received_at, "received_at"),
        )


@dataclass(frozen=True, slots=True)
class SecEvidenceGap:
    cik: int
    tickers: tuple[str, ...]
    status_code: Literal[404]
    received_at: datetime

    @classmethod
    def create(
        cls,
        cik: int,
        tickers: tuple[str, ...],
        status_code: int,
        received_at: datetime,
    ) -> SecEvidenceGap:
        if (
            type(cik) is not int
            or cik <= 0
            or type(tickers) is not tuple
            or not tickers
            or any(type(ticker) is not str or not ticker for ticker in tickers)
            or tickers != tuple(sorted(set(tickers)))
            or status_code != 404
        ):
            raise ValueError("SEC evidence gap is invalid")
        return cls(cik, tickers, 404, _aware(received_at, "received_at"))


@dataclass(frozen=True, slots=True)
class SecEvidenceBundle:
    fundamentals: pd.DataFrame
    facts: pd.DataFrame
    pages: tuple[SecEvidencePage, ...]
    received_at: datetime
    fundamentals_checksum: str
    facts_checksum: str
    content_checksum: str
    gaps: tuple[SecEvidenceGap, ...] = ()

    @classmethod
    def create(
        cls,
        fundamentals: pd.DataFrame,
        facts: pd.DataFrame,
        pages: tuple[SecEvidencePage, ...],
        received_at: datetime,
        *,
        gaps: tuple[SecEvidenceGap, ...] = (),
    ) -> SecEvidenceBundle:
        if not isinstance(fundamentals, pd.DataFrame) or not isinstance(facts, pd.DataFrame):
            raise ValueError("SEC evidence frames are invalid")
        received = _aware(received_at, "received_at")
        if (
            not pages
            or any(not isinstance(page, SecEvidencePage) for page in pages)
            or any(page.received_at > received for page in pages)
            or pages[0].kind != "ticker_map"
            or type(gaps) is not tuple
            or any(not isinstance(gap, SecEvidenceGap) for gap in gaps)
            or any(gap.received_at > received for gap in gaps)
            or tuple(gap.cik for gap in gaps) != tuple(sorted({gap.cik for gap in gaps}))
        ):
            raise ValueError("SEC evidence pages or gaps are invalid")
        fundamentals_checksum = _frame_checksum(fundamentals)
        facts_checksum = _frame_checksum(facts)
        identity = {
            "pages": [
                {
                    "sequence": sequence,
                    "kind": page.kind,
                    "cik": page.cik,
                    "sha256": page.sha256,
                    "received_at": page.received_at.isoformat(),
                }
                for sequence, page in enumerate(pages, start=1)
            ],
            "received_at": received.isoformat(),
            "fundamentals_checksum": fundamentals_checksum,
            "facts_checksum": facts_checksum,
            "gaps": [
                {
                    "cik": gap.cik,
                    "kind": "company_facts_not_found",
                    "received_at": gap.received_at.isoformat(),
                    "status_code": gap.status_code,
                    "tickers": list(gap.tickers),
                }
                for gap in gaps
            ],
        }
        checksum = hashlib.sha256(
            json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        return cls(
            fundamentals.copy(deep=True),
            facts.copy(deep=True),
            tuple(pages),
            received,
            fundamentals_checksum,
            facts_checksum,
            checksum,
            tuple(gaps),
        )


class SecFundamentalProvider:
    TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
    FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"

    def __init__(
        self,
        user_agent: str,
        *,
        transport: httpx.BaseTransport | None = None,
        sleeper: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        if not user_agent.strip():
            raise ProviderError(
                "SEC_USER_AGENT is required before SEC requests",
                category="authentication",
                retryable=False,
                provider="sec_edgar",
                dataset="company_facts",
            )
        self.user_agent = user_agent.strip()
        self.transport = transport
        self.sleeper = sleeper
        self.monotonic = monotonic
        self.clock = clock
        self._last_request_at: float | None = None

    def _pace(self) -> None:
        now = self.monotonic()
        if self._last_request_at is not None:
            remaining = 0.12 - (now - self._last_request_at)
            if remaining > 0:
                self.sleeper(remaining)
        self._last_request_at = self.monotonic()

    def _get_page(
        self,
        client: httpx.Client,
        url: str,
        kind: Literal["ticker_map", "company_facts"],
        cik: int | None,
    ) -> tuple[dict[str, Any], SecEvidencePage]:
        self._pace()
        try:
            response = client.get(url)
            response.raise_for_status()
            content = response.content
            if len(content) > _MAX_RESPONSE_BYTES:
                raise ValueError("response is oversized")
            payload = json.loads(content)
            if not isinstance(payload, dict):
                raise ValueError("root must be an object")
            if kind == "company_facts" and _canonical_cik(payload.get("cik")) != cik:
                raise ValueError("companyfacts CIK does not match the requested endpoint")
            received_at = _aware(self.clock(), "clock")
            return payload, SecEvidencePage.create(kind, cik, content, received_at)
        except httpx.HTTPStatusError as error:
            status = error.response.status_code
            categories = {403: "license", 429: "rate_limited"}
            raise ProviderError(
                "SEC request failed",
                category=categories.get(status, "unavailable"),
                retryable=status == 429 or status >= 500,
                status_code=status,
                provider="sec_edgar",
                dataset="company_facts",
            ) from error
        except httpx.HTTPError as error:
            raise ProviderError(
                "SEC network request failed",
                category="network",
                retryable=True,
                provider="sec_edgar",
                dataset="company_facts",
            ) from error
        except (ValueError, TypeError) as error:
            raise ProviderError(
                "SEC response schema changed",
                category="schema_changed",
                retryable=False,
                provider="sec_edgar",
                dataset="company_facts",
            ) from error

    @staticmethod
    def _ticker_map(payload: Mapping[str, Any]) -> dict[str, int]:
        result: dict[str, int] = {}
        for item in payload.values():
            if isinstance(item, dict) and "ticker" in item and "cik_str" in item:
                result[str(item["ticker"]).upper().replace(".", "-")] = int(item["cik_str"])
        return result

    @staticmethod
    def _fact_timestamps(entry: Mapping[str, Any]) -> tuple[date, datetime | None, datetime]:
        filed_date = date.fromisoformat(entry["filed"])
        accepted_raw = entry.get("accepted")
        if isinstance(accepted_raw, str):
            try:
                accepted = datetime.fromisoformat(accepted_raw.replace("Z", "+00:00"))
                if (
                    accepted.tzinfo is not None
                    and accepted.utcoffset() is not None
                    and accepted.astimezone(ZoneInfo("America/New_York")).date() == filed_date
                ):
                    accepted = accepted.astimezone(UTC)
                    return filed_date, accepted, accepted
            except ValueError:
                pass
        available_at = datetime.combine(
            filed_date + timedelta(days=1),
            dt_time.min,
            ZoneInfo("America/New_York"),
        ).astimezone(UTC)
        return filed_date, None, available_at

    @staticmethod
    def map_company_facts(ticker: str, payload: Mapping[str, Any]) -> list[FinancialFact]:
        cik = _canonical_cik(payload.get("cik"))
        if cik is None:
            raise ValueError("SEC companyfacts CIK is invalid")
        result: list[FinancialFact] = []
        identities: set[FinancialFact] = set()
        for taxonomy, tagged in payload.get("facts", {}).items():
            allowed_tags = _MATERIALIZED_FACT_TAGS_BY_TAXONOMY.get(taxonomy, frozenset())
            for tag, definition in tagged.items():
                if tag not in allowed_tags:
                    continue
                for unit, entries in definition.get("units", {}).items():
                    for entry in entries:
                        try:
                            filing_date, accepted_at, available_at = (
                                SecFundamentalProvider._fact_timestamps(entry)
                            )
                            start = (
                                date.fromisoformat(entry["start"]) if entry.get("start") else None
                            )
                            end = date.fromisoformat(entry["end"])
                            accession = str(entry.get("accn") or "")
                            fact = FinancialFact(
                                ticker=ticker,
                                cik=cik,
                                taxonomy=taxonomy,
                                tag=tag,
                                value=float(entry["val"]),
                                unit=unit,
                                start=start,
                                end=end,
                                fiscal_year=int(entry.get("fy") or entry["end"][:4]),
                                fiscal_period=str(entry.get("fp") or ""),
                                form=str(entry["form"]),
                                filing_date=filing_date,
                                accepted_at=accepted_at,
                                available_at=available_at,
                                accession=accession,
                                frame=entry.get("frame"),
                            )
                            if fact in identities:
                                continue
                            identities.add(fact)
                            result.append(fact)
                        except (KeyError, TypeError, ValueError):
                            continue
        return result

    @staticmethod
    def _facts_frame(facts: list[FinancialFact]) -> pd.DataFrame:
        columns = [
            "ticker",
            "cik",
            "tag",
            "value",
            "unit",
            "period_start",
            "period_end",
            "fiscal_year",
            "fiscal_period",
            "form",
            "filing_date",
            "accepted_at",
            "available_at",
            "accession",
        ]
        return pd.DataFrame(
            [
                {
                    "ticker": fact.ticker,
                    "cik": fact.cik,
                    "tag": fact.tag,
                    "value": fact.value,
                    "unit": fact.unit,
                    "period_start": fact.start,
                    "period_end": fact.end,
                    "fiscal_year": fact.fiscal_year,
                    "fiscal_period": fact.fiscal_period,
                    "form": fact.form,
                    "filing_date": fact.filing_date,
                    "accepted_at": fact.accepted_at,
                    "available_at": fact.available_at,
                    "accession": fact.accession,
                }
                for fact in facts
            ],
            columns=columns,
        )

    def fundamentals_with_facts(
        self,
        tickers: list[str],
        decision_time: datetime,
        latest_prices: Mapping[str, float],
    ) -> tuple[pd.DataFrame, pd.DataFrame]:
        bundle = self.fundamentals_with_evidence(tickers, decision_time, latest_prices)
        return bundle.fundamentals, bundle.facts

    def fundamentals_with_evidence(
        self,
        tickers: list[str],
        decision_time: datetime,
        latest_prices: Mapping[str, float],
        *,
        cik_by_ticker: Mapping[str, int] | None = None,
        historical_ciks_by_ticker: Mapping[str, tuple[int, ...]] | None = None,
    ) -> SecEvidenceBundle:
        decision = _aware(decision_time, "decision_time")
        normalized_tickers = [ticker.upper().replace(".", "-") for ticker in tickers]
        requested_tickers = set(normalized_tickers)
        pinned_ciks: dict[str, int] = {}
        if cik_by_ticker is not None and not isinstance(cik_by_ticker, Mapping):
            raise ValueError("SEC pinned ticker identity is invalid")
        for raw_ticker, raw_cik in (cik_by_ticker or {}).items():
            if type(raw_ticker) is not str:
                raise ValueError("SEC pinned ticker identity is invalid")
            ticker = raw_ticker.upper().replace(".", "-")
            if (
                not ticker
                or ticker not in requested_tickers
                or ticker in pinned_ciks
                or type(raw_cik) is not int
                or raw_cik <= 0
            ):
                raise ValueError("SEC pinned ticker identity is invalid")
            pinned_ciks[ticker] = raw_cik
        historical_ciks: dict[str, tuple[int, ...]] = {}
        if historical_ciks_by_ticker is not None and not isinstance(
            historical_ciks_by_ticker, Mapping
        ):
            raise ValueError("SEC historical ticker identity is invalid")
        for raw_ticker, raw_ciks in (historical_ciks_by_ticker or {}).items():
            if type(raw_ticker) is not str:
                raise ValueError("SEC historical ticker identity is invalid")
            ticker = raw_ticker.upper().replace(".", "-")
            if (
                not ticker
                or ticker not in requested_tickers
                or ticker in historical_ciks
                or type(raw_ciks) is not tuple
                or not raw_ciks
                or any(type(cik) is not int or cik <= 0 for cik in raw_ciks)
                or len(set(raw_ciks)) != len(raw_ciks)
            ):
                raise ValueError("SEC historical ticker identity is invalid")
            historical_ciks[ticker] = raw_ciks
        headers = {
            "User-Agent": self.user_agent,
            "Accept-Encoding": "gzip, deflate",
            "Accept": "application/json",
        }
        rows: list[dict[str, Any]] = []
        all_facts: list[FinancialFact] = []
        pages: list[SecEvidencePage] = []
        gaps: list[SecEvidenceGap] = []
        with httpx.Client(
            headers=headers,
            timeout=30,
            follow_redirects=True,
            transport=self.transport,
        ) as client:
            ticker_payload, ticker_page = self._get_page(
                client, self.TICKERS_URL, "ticker_map", None
            )
            pages.append(ticker_page)
            ticker_map = self._ticker_map(ticker_payload)
            current_ciks = {
                ticker: cik
                for ticker in normalized_tickers
                if (
                    cik := (
                        ticker_map.get(ticker) if cik_by_ticker is None else pinned_ciks.get(ticker)
                    )
                )
                is not None
            }
            ciks_by_ticker: dict[str, tuple[int, ...]] = {}
            for ticker in normalized_tickers:
                cik_sequence = (*historical_ciks.get(ticker, ()),)
                current_cik = current_ciks.get(ticker)
                if current_cik is not None and current_cik not in cik_sequence:
                    cik_sequence = (*cik_sequence, current_cik)
                ciks_by_ticker[ticker] = cik_sequence
            resolved: dict[int, list[str]] = {}
            for ticker in normalized_tickers:
                if not ciks_by_ticker[ticker]:
                    continue
                if current_ciks.get(ticker) is not None and ticker not in latest_prices:
                    raise ValueError("SEC ticker price is unavailable")
                for cik in ciks_by_ticker[ticker]:
                    resolved.setdefault(cik, []).append(ticker)
            facts_by_ticker_and_cik: dict[tuple[str, int], list[FinancialFact]] = {}
            for cik in sorted(resolved):
                try:
                    payload, page = self._get_page(
                        client,
                        self.FACTS_URL.format(cik=cik),
                        "company_facts",
                        cik,
                    )
                except ProviderError as error:
                    is_current_identity = any(
                        current_ciks.get(ticker) == cik for ticker in resolved[cik]
                    )
                    if error.status_code != 404 or is_current_identity:
                        raise
                    gaps.append(
                        SecEvidenceGap.create(
                            cik,
                            tuple(sorted(set(resolved[cik]))),
                            404,
                            self.clock(),
                        )
                    )
                    continue
                pages.append(page)
                for ticker in resolved[cik]:
                    facts = [
                        fact
                        for fact in self.map_company_facts(ticker, payload)
                        if fact.available_at <= decision
                    ]
                    facts_by_ticker_and_cik[(ticker, cik)] = facts
                    all_facts.extend(facts)
            for ticker in normalized_tickers:
                current_cik = current_ciks.get(ticker)
                if current_cik is None:
                    continue
                result = compute_company_fundamentals(
                    facts_by_ticker_and_cik[(ticker, current_cik)],
                    decision_time=decision,
                    price=latest_prices[ticker],
                )
                rows.append(
                    {
                        "ticker": result.ticker,
                        "observed_at": result.observed_at,
                        "available_at": result.available_at,
                        "return_on_equity": result.return_on_equity,
                        "net_margin": result.net_margin,
                        "free_cash_flow_margin": result.free_cash_flow_margin,
                        "debt_to_equity": result.debt_to_equity,
                        "earnings_yield": result.earnings_yield,
                        "free_cash_flow_yield": result.free_cash_flow_yield,
                        "factor_coverage": result.factor_coverage,
                        "provider": result.provider,
                    }
                )
        received_at = max(
            [*(page.received_at for page in pages), *(gap.received_at for gap in gaps)]
        )
        return SecEvidenceBundle.create(
            pd.DataFrame(rows),
            self._facts_frame(all_facts),
            tuple(pages),
            received_at,
            gaps=tuple(gaps),
        )

    def fundamentals(
        self,
        tickers: list[str],
        decision_time: datetime,
        latest_prices: Mapping[str, float],
    ) -> pd.DataFrame:
        current, _facts = self.fundamentals_with_facts(tickers, decision_time, latest_prices)
        return current


__all__ = [
    "SecEvidenceBundle",
    "SecEvidenceGap",
    "SecEvidencePage",
    "SecFundamentalProvider",
]
