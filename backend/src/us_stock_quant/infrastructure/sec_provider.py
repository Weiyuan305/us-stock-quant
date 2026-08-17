from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime, timedelta
from datetime import time as dt_time
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pandas as pd

from us_stock_quant.domain.fundamentals import FinancialFact, compute_company_fundamentals
from us_stock_quant.infrastructure.provider_errors import ProviderError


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
    ) -> None:
        if not user_agent.strip():
            raise ProviderError(
                "SEC_USER_AGENT is required before SEC requests",
                category="authentication",
                retryable=False,
            )
        self.user_agent = user_agent.strip()
        self.transport = transport
        self.sleeper = sleeper
        self.monotonic = monotonic
        self._last_request_at: float | None = None

    def _pace(self) -> None:
        now = self.monotonic()
        if self._last_request_at is not None:
            remaining = 0.12 - (now - self._last_request_at)
            if remaining > 0:
                self.sleeper(remaining)
        self._last_request_at = self.monotonic()

    def _get_json(self, client: httpx.Client, url: str) -> dict[str, Any]:
        self._pace()
        try:
            response = client.get(url)
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, dict):
                raise ValueError("root must be an object")
            return payload
        except httpx.HTTPStatusError as error:
            status = error.response.status_code
            categories = {403: "license", 429: "rate_limited"}
            raise ProviderError(
                "SEC request failed",
                category=categories.get(status, "unavailable"),
                retryable=status == 429 or status >= 500,
                status_code=status,
            ) from error
        except httpx.HTTPError as error:
            raise ProviderError(
                "SEC network request failed", category="network", retryable=True
            ) from error
        except (ValueError, TypeError) as error:
            raise ProviderError(
                "SEC response schema changed", category="schema_changed", retryable=False
            ) from error

    @staticmethod
    def _ticker_map(payload: Mapping[str, Any]) -> dict[str, int]:
        result: dict[str, int] = {}
        for item in payload.values():
            if isinstance(item, dict) and "ticker" in item and "cik_str" in item:
                result[str(item["ticker"]).upper().replace(".", "-")] = int(item["cik_str"])
        return result

    @staticmethod
    def _fact_availability(entry: Mapping[str, Any]) -> datetime:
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
                    return accepted.astimezone(UTC)
            except ValueError:
                pass
        return datetime.combine(
            filed_date + timedelta(days=1),
            dt_time.min,
            ZoneInfo("America/New_York"),
        ).astimezone(UTC)

    @staticmethod
    def map_company_facts(ticker: str, payload: Mapping[str, Any]) -> list[FinancialFact]:
        cik = int(payload["cik"])
        result: list[FinancialFact] = []
        identities: set[tuple[str, str, date | None, date, datetime]] = set()
        for taxonomy, tagged in payload.get("facts", {}).items():
            for tag, definition in tagged.items():
                for unit, entries in definition.get("units", {}).items():
                    for entry in entries:
                        try:
                            filed = SecFundamentalProvider._fact_availability(entry)
                            start = (
                                date.fromisoformat(entry["start"]) if entry.get("start") else None
                            )
                            end = date.fromisoformat(entry["end"])
                            accession = str(entry.get("accn") or "")
                            identity = (accession, str(tag), start, end, filed)
                            if identity in identities:
                                continue
                            identities.add(identity)
                            result.append(
                                FinancialFact(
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
                                    filed_at=filed,
                                    accession=accession,
                                    frame=entry.get("frame"),
                                )
                            )
                        except (KeyError, TypeError, ValueError):
                            continue
        return result

    @staticmethod
    def _facts_frame(facts: list[FinancialFact]) -> pd.DataFrame:
        columns = [
            "ticker",
            "tag",
            "value",
            "unit",
            "period_start",
            "period_end",
            "fiscal_year",
            "fiscal_period",
            "form",
            "filed_at",
            "accession",
        ]
        return pd.DataFrame(
            [
                {
                    "ticker": fact.ticker,
                    "tag": fact.tag,
                    "value": fact.value,
                    "unit": fact.unit,
                    "period_start": fact.start,
                    "period_end": fact.end,
                    "fiscal_year": fact.fiscal_year,
                    "fiscal_period": fact.fiscal_period,
                    "form": fact.form,
                    "filed_at": fact.filed_at,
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
        headers = {
            "User-Agent": self.user_agent,
            "Accept-Encoding": "gzip, deflate",
            "Accept": "application/json",
        }
        rows: list[dict[str, Any]] = []
        all_facts: list[FinancialFact] = []
        with httpx.Client(
            headers=headers,
            timeout=30,
            follow_redirects=True,
            transport=self.transport,
        ) as client:
            ticker_map = self._ticker_map(self._get_json(client, self.TICKERS_URL))
            for raw_ticker in tickers:
                ticker = raw_ticker.upper().replace(".", "-")
                cik = ticker_map.get(ticker)
                if cik is None:
                    continue
                payload = self._get_json(client, self.FACTS_URL.format(cik=cik))
                facts = self.map_company_facts(ticker, payload)
                all_facts.extend(facts)
                result = compute_company_fundamentals(
                    facts,
                    decision_time=decision_time,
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
        return pd.DataFrame(rows), self._facts_frame(all_facts)

    def fundamentals(
        self,
        tickers: list[str],
        decision_time: datetime,
        latest_prices: Mapping[str, float],
    ) -> pd.DataFrame:
        current, _facts = self.fundamentals_with_facts(tickers, decision_time, latest_prices)
        return current
