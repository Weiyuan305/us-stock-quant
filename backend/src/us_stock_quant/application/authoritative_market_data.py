from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Literal

import pandas as pd

from us_stock_quant.application.corporate_action_evidence import CorporateActionCoverage
from us_stock_quant.application.market_reconciliation import (
    MarketEvidenceReconciler,
    MarketReconciliation,
)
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
    primary_content_checksum: str
    primary_row_count: int
    primary_latest_available_at: datetime
    secondary_provider: Literal["massive_bars"]
    secondary_receipt_id: str
    secondary_content_checksum: str
    secondary_row_count: int
    secondary_latest_available_at: datetime
    reconciliation: MarketReconciliation
    corporate_action_receipt_ids: tuple[str, ...]
    corporate_action_receipts: tuple[tuple[str, str], ...]
    corporate_action_content_checksums: tuple[tuple[str, str], ...]
    corporate_action_row_counts: tuple[tuple[str, int], ...]
    evidence_as_of: datetime
    exclusions: tuple[tuple[str, str], ...]
    checksum: str


@dataclass(frozen=True, slots=True)
class IndexDatasetResult:
    frame: pd.DataFrame
    provider: Literal["cboe_indices"]
    dataset: Literal["us_index_daily_bars"]
    receipt_id: str
    content_checksum: str
    row_count: int
    latest_available_at: datetime
    evidence_as_of: datetime
    checksum: str


class AuthoritativeMarketDataService:
    def __init__(
        self,
        *,
        usage_authority: object,
        market_evidence: object,
        corporate_actions: object,
        massive_provider: object,
        index_provider: object,
        reconciler: MarketEvidenceReconciler,
        clock=lambda: datetime.now(UTC),  # type: ignore[no-untyped-def]
    ) -> None:
        self.usage_authority = usage_authority
        self.market_evidence = market_evidence
        self.corporate_actions = corporate_actions
        self.massive_provider = massive_provider
        self.index_provider = index_provider
        self.reconciler = reconciler
        self.clock = clock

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
            self._resolve("alpaca_sip", permission, observed)
        secondary_request = EvidenceRequest.massive_daily_bars(request.symbols, start, end)
        for permission in (purpose, "raw_storage"):
            self._resolve("massive_bars", permission, observed)
        for provider in ("alpaca_corporate_actions", "massive_corporate_actions"):
            for permission in (purpose, "raw_storage"):
                self._resolve_dataset(
                    provider,
                    "us_equity_corporate_actions",
                    permission,
                    observed,
                )

        capture = getattr(self.market_evidence, "capture", None)
        load_bars = getattr(self.market_evidence, "daily_bars", None)
        refresh_actions = getattr(self.corporate_actions, "refresh", None)
        if not callable(capture) or not callable(load_bars) or not callable(refresh_actions):
            raise ValueError("authoritative market data dependencies are invalid")
        receipt = capture(request)
        rows = tuple(load_bars(receipt.id))
        secondary_receipt = capture(secondary_request, self.massive_provider)
        secondary_rows = tuple(load_bars(secondary_receipt.id))
        coverage = refresh_actions(symbols=request.symbols, start=start, end=end)
        if not isinstance(coverage, CorporateActionCoverage):
            raise ValueError("corporate action coverage is invalid")
        completed_at = _aware(self.clock())
        evidence_times = [receipt.received_at, secondary_receipt.received_at]
        if coverage.received_at is not None:
            evidence_times.append(_aware(coverage.received_at))
        if any(item > completed_at for item in evidence_times):
            raise ValueError("market evidence receipt is in the future")

        self._validate_rows(rows, request=request, as_of=completed_at)
        self._validate_rows(
            secondary_rows,
            request=secondary_request,
            as_of=completed_at,
        )
        primary_latest_available_at = max(row.available_at for row in rows)
        secondary_latest_available_at = max(row.available_at for row in secondary_rows)
        evidence_as_of = max(
            observed,
            *evidence_times,
            primary_latest_available_at,
            secondary_latest_available_at,
        )
        reconciliation = self.reconciler.reconcile(
            self._reconciliation_frame(rows, receipt.id),
            self._reconciliation_frame(secondary_rows, secondary_receipt.id),
        )
        exclusions = [
            *self._action_exclusions(request.symbols, coverage, evidence_as_of),
            *reconciliation.exclusions,
        ]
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
        load_receipt = getattr(self.market_evidence, "receipt", None)
        if not callable(load_receipt):
            raise ValueError("market evidence receipt loader is invalid")
        action_content_checksums = tuple(
            sorted(
                (
                    provider,
                    load_receipt(receipt_id).content_checksum,
                )
                for provider, receipt_id in coverage.receipt_by_provider
            )
        )
        action_row_counts = tuple(
            (
                provider,
                sum(record.provider == provider for record in coverage.records),
            )
            for provider, _receipt_id in sorted(coverage.receipt_by_provider)
        )
        checksum = canonical_checksum(
            {
                "row_checksums": bars["row_checksum"].tolist(),
                "primary_receipt_id": receipt.id,
                "secondary_receipt_id": secondary_receipt.id,
                "reconciliation_checksum": reconciliation.checksum,
                "corporate_action_receipt_ids": list(action_receipts),
                "corporate_action_row_counts": [list(item) for item in action_row_counts],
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
            primary_content_checksum=receipt.content_checksum,
            primary_row_count=len(rows),
            primary_latest_available_at=primary_latest_available_at,
            secondary_provider="massive_bars",
            secondary_receipt_id=secondary_receipt.id,
            secondary_content_checksum=secondary_receipt.content_checksum,
            secondary_row_count=len(secondary_rows),
            secondary_latest_available_at=secondary_latest_available_at,
            reconciliation=reconciliation,
            corporate_action_receipt_ids=action_receipts,
            corporate_action_receipts=tuple(sorted(coverage.receipt_by_provider)),
            corporate_action_content_checksums=action_content_checksums,
            corporate_action_row_counts=action_row_counts,
            evidence_as_of=evidence_as_of,
            exclusions=ordered_exclusions,
            checksum=checksum,
        )

    def build_index(
        self,
        *,
        symbol: str,
        start: date,
        end: date,
        as_of: datetime,
        purpose: DataPurpose = "live_decision",
    ) -> IndexDatasetResult:
        observed = _aware(as_of)
        if purpose not in {"live_decision", "historical_backtest"}:
            raise ValueError("authoritative index data purpose is invalid")
        if symbol != "I:VIX":
            raise ValueError("authoritative index symbol is invalid")
        request = EvidenceRequest.cboe_vix_daily_bars(start, end)
        for permission in (purpose, "raw_storage"):
            self._resolve_dataset(
                "cboe_indices",
                "us_index_daily_bars",
                permission,
                observed,
            )
        capture = getattr(self.market_evidence, "capture", None)
        load_bars = getattr(self.market_evidence, "daily_bars", None)
        if not callable(capture) or not callable(load_bars):
            raise ValueError("authoritative index data dependencies are invalid")
        receipt = capture(request, self.index_provider)
        rows = tuple(load_bars(receipt.id))
        completed_at = _aware(self.clock())
        if receipt.received_at > completed_at:
            raise ValueError("index evidence receipt is in the future")
        self._validate_rows(rows, request=request, as_of=completed_at)
        frame = pd.DataFrame(
            (
                {
                    "session": row.session,
                    "series": request.symbols[0].removeprefix("I:"),
                    "value": row.close,
                }
                for row in rows
            ),
            columns=["session", "series", "value"],
        )
        checksum = canonical_checksum(
            {
                "receipt_id": receipt.id,
                "row_checksums": [row.checksum for row in rows],
            }
        )
        latest_available_at = max(row.available_at for row in rows)
        return IndexDatasetResult(
            frame=frame,
            provider="cboe_indices",
            dataset="us_index_daily_bars",
            receipt_id=receipt.id,
            content_checksum=receipt.content_checksum,
            row_count=len(rows),
            latest_available_at=latest_available_at,
            evidence_as_of=max(observed, receipt.received_at, latest_available_at),
            checksum=checksum,
        )

    def _resolve(
        self,
        provider: Literal["alpaca_sip", "massive_bars"],
        permission: DataPermission,
        observed: datetime,
    ) -> None:
        self._resolve_dataset(
            provider,
            "us_equity_daily_bars",
            permission,
            observed,
        )

    def _resolve_dataset(
        self,
        provider: str,
        dataset: str,
        permission: DataPermission,
        observed: datetime,
    ) -> None:
        resolve = getattr(self.usage_authority, "resolve", None)
        if not callable(resolve):
            raise ValueError("data usage authority resolver is invalid")
        resolve(
            provider=provider,
            dataset=dataset,
            purpose=permission,
            now=observed,
        )

    @staticmethod
    def _reconciliation_frame(
        rows: tuple[MarketEvidenceRow, ...],
        receipt_id: str,
    ) -> pd.DataFrame:
        return pd.DataFrame(
            (
                {
                    "ticker": row.ticker,
                    "session": row.session,
                    "close": row.close,
                    "receipt_id": receipt_id,
                }
                for row in rows
            ),
            columns=["ticker", "session", "close", "receipt_id"],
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


__all__ = ["AuthoritativeMarketDataService", "IndexDatasetResult", "MarketDatasetResult"]
