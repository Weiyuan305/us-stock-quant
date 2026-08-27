from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Literal

import pandas as pd

from us_stock_quant.application.corporate_action_evidence import CorporateActionCoverage
from us_stock_quant.domain.data_authority import DataPermission, DataPurpose
from us_stock_quant.domain.market_evidence import (
    AuthoritativeMarketBar,
    CorporateActionMatch,
    EvidenceRequest,
    MarketEvidenceRow,
)
from us_stock_quant.domain.signals import canonical_checksum

_BAR_COLUMNS = [
    "session",
    "ticker",
    "open",
    "high",
    "low",
    "close",
    "adjustment_factor",
    "adjusted_open",
    "adjusted_high",
    "adjusted_low",
    "adjusted_close",
    "volume",
    "trade_count",
    "vwap",
    "available_at",
    "receipt_id",
    "action_checksum",
    "row_checksum",
]


def _aware(value: datetime) -> datetime:
    if type(value) is not datetime or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("authoritative market data as-of is invalid")
    return value.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class MarketDatasetResult:
    bars: pd.DataFrame
    primary_provider: Literal["alpaca_sip"]
    primary_receipt_id: str
    corporate_action_receipt_ids: tuple[str, ...]
    exclusions: tuple[tuple[str, str], ...]
    checksum: str


class AuthoritativeMarketDataService:
    def __init__(
        self,
        *,
        usage_authority: object,
        market_evidence: object,
        corporate_actions: object,
    ) -> None:
        self.usage_authority = usage_authority
        self.market_evidence = market_evidence
        self.corporate_actions = corporate_actions

    def build(
        self,
        *,
        symbols: tuple[str, ...],
        start: date,
        end: date,
        as_of: datetime,
        purpose: DataPurpose = "live_decision",
    ) -> MarketDatasetResult:
        observed = _aware(as_of)
        if purpose not in {"live_decision", "historical_backtest"}:
            raise ValueError("authoritative market data purpose is invalid")
        request = EvidenceRequest.sip_daily_bars(symbols, start, end)
        for permission in (purpose, "raw_storage", "derived_storage"):
            self._resolve(permission, observed)

        capture = getattr(self.market_evidence, "capture", None)
        load_bars = getattr(self.market_evidence, "daily_bars", None)
        refresh_actions = getattr(self.corporate_actions, "refresh", None)
        if not callable(capture) or not callable(load_bars) or not callable(refresh_actions):
            raise ValueError("authoritative market data dependencies are invalid")
        receipt = capture(request)
        if receipt.received_at > observed:
            raise ValueError("primary market evidence was received after as-of")
        rows = tuple(load_bars(receipt.id))
        coverage = refresh_actions(symbols=request.symbols, start=start, end=end)
        if not isinstance(coverage, CorporateActionCoverage):
            raise ValueError("corporate action coverage is invalid")

        self._validate_rows(rows, request=request, as_of=observed)
        exclusions = self._action_exclusions(request.symbols, coverage, observed)
        excluded = {ticker for ticker, _reason in exclusions}
        by_ticker = {
            ticker: tuple(
                sorted((row for row in rows if row.ticker == ticker), key=lambda row: row.session)
            )
            for ticker in request.symbols
        }
        for ticker, ticker_rows in by_ticker.items():
            if not ticker_rows:
                exclusions.append((ticker, "primary_market_data_missing"))
                excluded.add(ticker)

        confirmed = tuple(item for item in coverage.matches if item.status == "confirmed")
        action_factors: dict[tuple[str, str], Decimal] = {}
        for ticker in request.symbols:
            if ticker in excluded:
                continue
            ticker_matches = tuple(item for item in confirmed if item.ticker == ticker)
            try:
                for match in ticker_matches:
                    action_factors[(ticker, match.checksum)] = self._action_factor(
                        match,
                        by_ticker[ticker],
                    )
            except ValueError:
                exclusions.append((ticker, "corporate_action_incomplete"))
                excluded.add(ticker)

        output: list[AuthoritativeMarketBar] = []
        for row in sorted(rows, key=lambda item: (item.session, item.ticker)):
            if row.ticker in excluded:
                continue
            applicable = tuple(
                sorted(
                    (
                        item
                        for item in confirmed
                        if item.ticker == row.ticker and row.session < item.effective_date
                    ),
                    key=lambda item: (item.effective_date, item.action_type, item.checksum),
                )
            )
            factor = Decimal("1")
            for match in applicable:
                factor *= action_factors[(row.ticker, match.checksum)]
            action_checksum = canonical_checksum(
                {"corporate_action_matches": [item.checksum for item in applicable]}
            )
            output.append(
                AuthoritativeMarketBar.create(
                    row=row,
                    receipt_id=receipt.id,
                    adjustment_factor=factor,
                    action_checksum=action_checksum,
                )
            )

        bars = pd.DataFrame((item.to_record() for item in output), columns=_BAR_COLUMNS)
        ordered_exclusions = tuple(sorted(set(exclusions)))
        action_receipts = tuple(sorted(set(coverage.receipt_ids)))
        checksum = canonical_checksum(
            {
                "row_checksums": bars["row_checksum"].tolist(),
                "primary_receipt_id": receipt.id,
                "corporate_action_receipt_ids": list(action_receipts),
                "corporate_action_match_checksums": [
                    item.checksum
                    for item in sorted(
                        coverage.matches,
                        key=lambda item: (
                            item.ticker,
                            item.effective_date,
                            item.action_type,
                            item.checksum,
                        ),
                    )
                ],
                "exclusions": [list(item) for item in ordered_exclusions],
            }
        )
        return MarketDatasetResult(
            bars=bars,
            primary_provider="alpaca_sip",
            primary_receipt_id=receipt.id,
            corporate_action_receipt_ids=action_receipts,
            exclusions=ordered_exclusions,
            checksum=checksum,
        )

    def _resolve(self, permission: DataPermission, observed: datetime) -> None:
        resolve = getattr(self.usage_authority, "resolve", None)
        if not callable(resolve):
            raise ValueError("data usage authority resolver is invalid")
        resolve(
            provider="alpaca_sip",
            dataset="us_equity_daily_bars",
            purpose=permission,
            now=observed,
        )

    @staticmethod
    def _validate_rows(
        rows: tuple[MarketEvidenceRow, ...],
        *,
        request: EvidenceRequest,
        as_of: datetime,
    ) -> None:
        if any(not isinstance(row, MarketEvidenceRow) for row in rows):
            raise ValueError("primary market evidence row is invalid")
        identities = [(row.session, row.ticker) for row in rows]
        if len(identities) != len(set(identities)):
            raise ValueError("primary market evidence contains duplicate session and ticker")
        expected_symbols = set(request.symbols)
        for row in rows:
            if (
                row.ticker not in expected_symbols
                or not request.start <= row.session <= request.end
            ):
                raise ValueError("primary market evidence row is out of requested range")
            if row.available_at > as_of:
                raise ValueError("primary market evidence is available after as-of")

    @staticmethod
    def _action_exclusions(
        symbols: tuple[str, ...],
        coverage: CorporateActionCoverage,
        as_of: datetime,
    ) -> list[tuple[str, str]]:
        if coverage.provider_failures or len(set(coverage.receipt_ids)) < 2:
            return [(ticker, "corporate_action_sources_unavailable") for ticker in symbols]
        records = {record.checksum: record for record in coverage.records}
        excluded: set[str] = set()
        for match in coverage.matches:
            if match.ticker not in symbols:
                raise ValueError("corporate action coverage contains an unrequested symbol")
            late_source = any(
                checksum not in records or records[checksum].received_at > as_of
                for checksum in match.source_event_checksums
            )
            if match.status != "confirmed" or late_source:
                excluded.add(match.ticker)
        return [(ticker, "corporate_action_unconfirmed") for ticker in sorted(excluded)]

    @staticmethod
    def _action_factor(
        match: CorporateActionMatch,
        rows: tuple[MarketEvidenceRow, ...],
    ) -> Decimal:
        if match.action_type == "split":
            if match.ratio is None or match.ratio <= 0:
                raise ValueError("confirmed split economics are invalid")
            return Decimal("1") / match.ratio
        if match.cash is None or match.cash <= 0 or match.currency != "USD":
            raise ValueError("confirmed dividend economics are invalid")
        prior = tuple(row for row in rows if row.session < match.effective_date)
        if not prior:
            raise ValueError("dividend previous close is unavailable")
        previous_close = Decimal(str(prior[-1].close))
        if previous_close <= match.cash:
            raise ValueError("confirmed dividend economics are invalid")
        return (previous_close - match.cash) / previous_close


__all__ = ["AuthoritativeMarketDataService", "MarketDatasetResult"]
