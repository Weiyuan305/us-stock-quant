from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Literal

import pandas as pd

from us_stock_quant.application.corporate_action_evidence import (
    CorporateActionCoverage,
    build_split_adjustment_check,
)
from us_stock_quant.application.market_reconciliation import (
    MarketEvidenceReconciler,
    MarketReconciliation,
)
from us_stock_quant.domain.data_authority import DataPermission, DataPurpose
from us_stock_quant.domain.data_bootstrap import SourceReceipt
from us_stock_quant.domain.market_evidence import (
    AuthoritativeMarketBar,
    CorporateActionCandidate,
    CorporateActionMatch,
    EvidenceReceipt,
    EvidenceRequest,
    MarketEvidenceRow,
    SplitAdjustmentCheck,
)
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.infrastructure.alpaca_sip_provider import EvidenceProviderError
from us_stock_quant.infrastructure.massive_evidence_window import MassiveEvidenceWindow
from us_stock_quant.infrastructure.provider_errors import ProviderError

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
    primary_raw_checksum: str
    primary_parser_version: str
    primary_received_at: datetime
    primary_content_checksum: str
    primary_row_count: int
    primary_latest_available_at: datetime
    primary_adjusted_receipt_id: str
    primary_adjusted_raw_checksum: str
    primary_adjusted_parser_version: str
    primary_adjusted_received_at: datetime
    primary_adjusted_content_checksum: str
    primary_adjusted_row_count: int
    primary_adjusted_latest_available_at: datetime
    secondary_provider: Literal["massive_bars"]
    secondary_receipt_id: str
    secondary_receipt_ids: tuple[str, ...]
    secondary_raw_checksum: str
    secondary_parser_version: str
    secondary_received_at: datetime
    secondary_content_checksum: str
    secondary_row_count: int
    secondary_latest_available_at: datetime
    secondary_coverage_start: date
    secondary_coverage_end: date
    secondary_symbol_count: int
    reconciliation: MarketReconciliation
    corporate_action_receipt_ids: tuple[str, ...]
    corporate_action_receipts: tuple[tuple[str, str], ...]
    corporate_action_content_checksums: tuple[tuple[str, str], ...]
    corporate_action_raw_checksums: tuple[tuple[str, str], ...]
    corporate_action_parser_versions: tuple[tuple[str, str], ...]
    corporate_action_row_counts: tuple[tuple[str, int], ...]
    corporate_action_received_times: tuple[tuple[str, datetime], ...]
    corporate_action_received_at: datetime
    evidence_as_of: datetime
    exclusions: tuple[tuple[str, str], ...]
    corporate_action_warnings: tuple[tuple[str, str], ...]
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
        reconciler: MarketEvidenceReconciler,
        bootstrap_repository: object | None = None,
        bootstrap_evidence_store: object | None = None,
        data_bootstrap: object | None = None,
        massive_provider: object | None = None,
        index_provider: object | None = None,
        clock=lambda: datetime.now(UTC),  # type: ignore[no-untyped-def]
    ) -> None:
        self.usage_authority = usage_authority
        self.market_evidence = market_evidence
        self.corporate_actions = corporate_actions
        self.bootstrap_repository = bootstrap_repository
        self.bootstrap_evidence_store = bootstrap_evidence_store
        self.data_bootstrap = data_bootstrap
        self.massive_provider = massive_provider
        self.index_provider = index_provider
        self.reconciler = reconciler
        self.clock = clock

    def build(
        self,
        *,
        symbols: tuple[str, ...],
        verification_symbols: tuple[str, ...] | None = None,
        start: date,
        end: date,
        as_of: datetime,
        purpose: DataPurpose = "live_decision",
        progress: Callable[..., None] | None = None,
    ) -> MarketDatasetResult:
        observed = _aware(as_of)
        if purpose not in {"live_decision", "historical_backtest"}:
            raise ValueError("authoritative market data purpose is invalid")
        request = EvidenceRequest.sip_daily_bars(symbols, start, end)
        adjusted_request = EvidenceRequest.sip_daily_bars(
            symbols,
            start,
            end,
            adjustment="all",
        )
        verified = (
            request.symbols
            if verification_symbols is None
            else EvidenceRequest.massive_daily_bars(
                verification_symbols,
                start,
                end,
            ).symbols
        )
        if not verified or not set(verified).issubset(request.symbols):
            raise ValueError("market verification symbols are invalid")
        secondary_start = max(start, end - timedelta(days=729))
        secondary_request = EvidenceRequest.massive_daily_bars(
            verified,
            secondary_start,
            end,
        )
        for permission in (purpose, "raw_storage", "derived_storage"):
            self._resolve("alpaca_sip", permission, observed)
        for permission in (purpose, "raw_storage", "derived_storage"):
            self._resolve("massive_bars", permission, observed)
        for permission in (purpose, "raw_storage"):
            self._resolve_dataset(
                "alpaca_corporate_actions",
                "us_equity_corporate_actions",
                permission,
                observed,
            )
            self._resolve_dataset(
                "massive_corporate_actions",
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
        adjusted_receipt = capture(adjusted_request)
        adjusted_rows = tuple(load_bars(adjusted_receipt.id))
        coverage = refresh_actions(
            symbols=request.symbols,
            start=start,
            end=end,
            split_check_builder=lambda candidates, received_at: self._split_adjustment_checks(
                candidates,
                start=start,
                end=end,
                observed_at=received_at,
            ),
        )
        if not isinstance(coverage, CorporateActionCoverage):
            raise ValueError("corporate action coverage is invalid")
        if coverage.provider_failures:
            failure = coverage.provider_failures[0]
            raise EvidenceProviderError(
                failure.code,
                failure.retryable,
                provider=failure.provider,
                dataset="us_equity_corporate_actions",
            )
        completed_at = _aware(self.clock())
        evidence_times = [receipt.received_at, adjusted_receipt.received_at]
        if coverage.received_at is not None:
            evidence_times.append(_aware(coverage.received_at))
        if any(item > completed_at for item in evidence_times):
            raise ValueError("market evidence receipt is in the future")

        self._validate_rows(rows, request=request, as_of=completed_at)
        self._validate_rows(adjusted_rows, request=adjusted_request, as_of=completed_at)
        if progress is not None:
            progress("alpaca_completed")
        secondary_receipt, secondary_rows, secondary_frame, secondary_window = (
            self._secondary_evidence(
                secondary_request,
                progress=(
                    None
                    if progress is None
                    else lambda completed, total: progress(
                        "massive_symbol_completed",
                        completed,
                        total,
                    )
                ),
            )
        )
        if progress is not None:
            progress("massive_completed")
        secondary_receipt_ids = (
            secondary_window.receipt_ids
            if secondary_window is not None
            else (secondary_receipt.id,)
        )
        secondary_received_at = (
            secondary_window.received_at
            if secondary_window is not None
            else secondary_receipt.received_at
        )
        primary_latest_available_at = max(row.available_at for row in rows)
        primary_adjusted_latest_available_at = max(row.available_at for row in adjusted_rows)
        secondary_latest_available_at = max(row.available_at for row in secondary_rows)
        evidence_as_of = max(
            observed,
            *evidence_times,
            secondary_received_at,
            primary_latest_available_at,
            primary_adjusted_latest_available_at,
            secondary_latest_available_at,
        )
        reconciliation = self.reconciler.reconcile(
            self._reconciliation_frame(
                tuple(
                    row
                    for row in rows
                    if row.ticker in set(verified) and row.session >= secondary_start
                ),
                receipt.id,
            ),
            secondary_frame,
        )
        corporate_action_warnings = tuple(
            sorted(set(self._action_exclusions(request.symbols, coverage, evidence_as_of)))
        )
        exclusions = [
            *reconciliation.exclusions,
            *(
                (ticker, "secondary_market_data_missing")
                for ticker, status in reconciliation.status_by_symbol.items()
                if status == "missing"
            ),
        ]
        excluded = {ticker for ticker, _reason in exclusions}
        grouped_rows: dict[str, list[MarketEvidenceRow]] = defaultdict(list)
        grouped_adjusted_rows: dict[str, list[MarketEvidenceRow]] = defaultdict(list)
        for row in rows:
            grouped_rows[row.ticker].append(row)
        for row in adjusted_rows:
            grouped_adjusted_rows[row.ticker].append(row)
        by_ticker = {
            ticker: tuple(sorted(grouped_rows.get(ticker, ()), key=lambda row: row.session))
            for ticker in request.symbols
        }
        adjusted_by_ticker = {
            ticker: tuple(
                sorted(grouped_adjusted_rows.get(ticker, ()), key=lambda row: row.session)
            )
            for ticker in request.symbols
        }
        for ticker, ticker_rows in by_ticker.items():
            if not ticker_rows:
                exclusions.append((ticker, "primary_market_data_missing"))
                excluded.add(ticker)
        for ticker in request.symbols:
            if ticker in excluded:
                continue
            raw_grid = tuple((row.session, row.ticker) for row in by_ticker[ticker])
            adjusted_grid = tuple((row.session, row.ticker) for row in adjusted_by_ticker[ticker])
            if raw_grid != adjusted_grid:
                exclusions.append((ticker, "primary_adjusted_market_data_missing"))
                excluded.add(ticker)
                continue
            try:
                for raw_row, adjusted_row in zip(
                    by_ticker[ticker],
                    adjusted_by_ticker[ticker],
                    strict=True,
                ):
                    AuthoritativeMarketBar.from_adjusted_view(
                        raw_row=raw_row,
                        adjusted_row=adjusted_row,
                        raw_receipt_id=receipt.id,
                        adjusted_receipt_id=adjusted_receipt.id,
                    )
            except ValueError:
                exclusions.append((ticker, "primary_adjustment_inconsistent"))
                excluded.add(ticker)

        bars = pd.DataFrame.from_records(
            (
                AuthoritativeMarketBar.from_adjusted_view(
                    raw_row=raw_row,
                    adjusted_row=adjusted_row,
                    raw_receipt_id=receipt.id,
                    adjusted_receipt_id=adjusted_receipt.id,
                ).to_record()
                for ticker in request.symbols
                if ticker not in excluded
                for raw_row, adjusted_row in zip(
                    by_ticker[ticker],
                    adjusted_by_ticker[ticker],
                    strict=True,
                )
            ),
            columns=_BAR_COLUMNS,
        ).sort_values(["session", "ticker"], ignore_index=True)
        ordered_exclusions = tuple(sorted(set(exclusions)))
        action_receipts = tuple(sorted(set(coverage.receipt_ids)))
        load_receipt = getattr(self.market_evidence, "receipt", None)
        if not callable(load_receipt):
            raise ValueError("market evidence receipt loader is invalid")
        action_evidence_receipts = tuple(
            (provider, load_receipt(receipt_id))
            for provider, receipt_id in coverage.receipt_by_provider
        )
        action_content_checksums = tuple(
            sorted(
                (
                    provider,
                    action_receipt.content_checksum,
                )
                for provider, action_receipt in action_evidence_receipts
            )
        )
        action_raw_checksums = tuple(
            sorted(
                (
                    provider,
                    canonical_checksum(list(action_receipt.page_checksums)),
                )
                for provider, action_receipt in action_evidence_receipts
            )
        )
        action_parser_versions = tuple(
            sorted(
                (provider, action_receipt.parser_version)
                for provider, action_receipt in action_evidence_receipts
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
                "primary_adjusted_receipt_id": adjusted_receipt.id,
                "secondary_receipt_ids": list(secondary_receipt_ids),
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
                "corporate_action_warnings": [list(item) for item in corporate_action_warnings],
            }
        )
        return MarketDatasetResult(
            bars=bars,
            primary_provider="alpaca_sip",
            primary_receipt_id=receipt.id,
            primary_raw_checksum=canonical_checksum(list(receipt.page_checksums)),
            primary_parser_version=receipt.parser_version,
            primary_received_at=receipt.received_at,
            primary_content_checksum=receipt.content_checksum,
            primary_row_count=len(rows),
            primary_latest_available_at=primary_latest_available_at,
            primary_adjusted_receipt_id=adjusted_receipt.id,
            primary_adjusted_raw_checksum=canonical_checksum(list(adjusted_receipt.page_checksums)),
            primary_adjusted_parser_version=adjusted_receipt.parser_version,
            primary_adjusted_received_at=adjusted_receipt.received_at,
            primary_adjusted_content_checksum=adjusted_receipt.content_checksum,
            primary_adjusted_row_count=len(adjusted_rows),
            primary_adjusted_latest_available_at=primary_adjusted_latest_available_at,
            secondary_provider="massive_bars",
            secondary_receipt_id=reconciliation.secondary_receipt_id,
            secondary_receipt_ids=secondary_receipt_ids,
            secondary_raw_checksum=(
                secondary_window.raw_checksum
                if secondary_window is not None
                else canonical_checksum(list(secondary_receipt.page_checksums))
            ),
            secondary_parser_version=(
                secondary_window.parser_version
                if secondary_window is not None
                else secondary_receipt.parser_version
            ),
            secondary_received_at=secondary_received_at,
            secondary_content_checksum=(
                secondary_window.content_checksum
                if secondary_window is not None
                else secondary_receipt.content_checksum
            ),
            secondary_row_count=(
                secondary_window.source_row_count
                if secondary_window is not None
                else len(secondary_rows)
            ),
            secondary_latest_available_at=secondary_latest_available_at,
            secondary_coverage_start=secondary_start,
            secondary_coverage_end=end,
            secondary_symbol_count=len(verified),
            reconciliation=reconciliation,
            corporate_action_receipt_ids=action_receipts,
            corporate_action_receipts=tuple(sorted(coverage.receipt_by_provider)),
            corporate_action_content_checksums=action_content_checksums,
            corporate_action_raw_checksums=action_raw_checksums,
            corporate_action_parser_versions=action_parser_versions,
            corporate_action_row_counts=action_row_counts,
            corporate_action_received_times=tuple(
                sorted(
                    (provider, _aware(action_receipt.received_at))
                    for provider, action_receipt in action_evidence_receipts
                )
            ),
            corporate_action_received_at=max(
                (
                    _aware(action_receipt.received_at)
                    for _provider, action_receipt in action_evidence_receipts
                ),
                default=completed_at,
            ),
            evidence_as_of=evidence_as_of,
            exclusions=ordered_exclusions,
            corporate_action_warnings=corporate_action_warnings,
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
                    "open": row.open,
                    "high": row.high,
                    "low": row.low,
                    "close": row.close,
                    "volume": row.volume,
                    "currency": "USD",
                    "adjustment": "raw",
                    "receipt_id": receipt_id,
                }
                for row in rows
            ),
            columns=[
                "ticker",
                "session",
                "open",
                "high",
                "low",
                "close",
                "volume",
                "currency",
                "adjustment",
                "receipt_id",
            ],
        )

    def _secondary_evidence(
        self,
        request: EvidenceRequest,
        *,
        progress: Callable[[int, int], None] | None = None,
    ) -> tuple[
        EvidenceReceipt, tuple[MarketEvidenceRow, ...], pd.DataFrame, MassiveEvidenceWindow | None
    ]:
        capture = getattr(self.market_evidence, "capture", None)
        load_bars = getattr(self.market_evidence, "daily_bars", None)
        if not callable(capture) or not callable(load_bars) or self.massive_provider is None:
            raise ProviderError(
                "Massive verification evidence is not configured",
                category="configuration",
                retryable=False,
                provider="massive_bars",
                dataset="us_equity_daily_bars",
            )
        receipt = (
            capture(request, self.massive_provider)
            if progress is None
            else capture(request, self.massive_provider, progress=progress)
        )
        completed_at = _aware(self.clock())
        if not isinstance(receipt, EvidenceReceipt) or receipt.received_at > completed_at:
            raise ValueError("Massive verification receipt is invalid")
        archived_window = getattr(self.market_evidence, "massive_window", None)
        window = (
            archived_window(receipt.id, as_of=completed_at) if callable(archived_window) else None
        )
        if window is not None and (
            not isinstance(window, MassiveEvidenceWindow) or window.request != request
        ):
            raise ValueError("Massive archive window is invalid")
        rows = window.rows if window is not None else tuple(load_bars(receipt.id))
        if not rows:
            raise ProviderError(
                "Massive verification returned no daily bars",
                category="point_in_time_incomplete",
                retryable=True,
                provider="massive_bars",
                dataset="us_equity_daily_bars",
            )
        self._validate_rows(rows, request=request, as_of=completed_at)
        frame_receipt = window.reconciliation_receipt_id if window is not None else receipt.id
        return receipt, rows, self._reconciliation_frame(rows, frame_receipt), window

    def _split_adjustment_checks(
        self,
        candidates: tuple[CorporateActionCandidate, ...],
        *,
        start: date,
        end: date,
        observed_at: datetime,
    ) -> tuple[SplitAdjustmentCheck, ...]:
        receipt_for = getattr(self.bootstrap_repository, "receipt_for", None)
        load_normalized = getattr(self.bootstrap_evidence_store, "load_normalized", None)
        if not callable(receipt_for) or not callable(load_normalized):
            raise ValueError("Twelve Data bootstrap dependencies are invalid")
        checks: list[SplitAdjustmentCheck] = []
        missing: set[str] = set()
        for candidate in candidates:
            if candidate.action_type != "split":
                continue
            receipts = {}
            for adjust in ("none", "splits"):
                receipt = receipt_for(
                    provider="twelve_data_bars",
                    dataset="us_equity_daily_bars",
                    symbol=candidate.ticker,
                    start=start,
                    end=end,
                    parameters={"adjust": adjust, "interval": "1day"},
                )
                if receipt is None:
                    missing.add(candidate.ticker)
                    break
                if not isinstance(receipt, SourceReceipt) or receipt.available_at > observed_at:
                    raise ValueError("Twelve Data split adjustment receipt is invalid")
                receipts[adjust] = receipt
            if len(receipts) != 2:
                continue
            raw = load_normalized(receipts["none"])
            adjusted = load_normalized(receipts["splits"])
            try:
                check = build_split_adjustment_check(
                    candidate,
                    raw,
                    adjusted,
                    raw_receipt_id=receipts["none"].id,
                    adjusted_receipt_id=receipts["splits"].id,
                    observed_at=observed_at,
                )
            except ProviderError as error:
                if error.category not in {"evidence_mismatch", "point_in_time_incomplete"}:
                    raise
            else:
                checks.append(check)
        enqueue_scope = getattr(self.data_bootstrap, "enqueue_scope", None)
        if missing and callable(enqueue_scope):
            symbols = tuple(sorted(missing))
            enqueue_scope(
                symbols,
                start,
                end,
                split_candidates=symbols,
            )
        return tuple(checks)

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
        if coverage.provider_failures:
            return [(ticker, "corporate_action_sources_unavailable") for ticker in symbols]
        if not coverage.formal_available and not coverage.matches:
            return [(ticker, "corporate_action_sources_unavailable") for ticker in symbols]
        records = {record.checksum: record for record in coverage.records}
        excluded: set[str] = set()
        for match in coverage.matches:
            if match.ticker not in symbols:
                raise ValueError("corporate action coverage contains an unrequested symbol")
            source_records = tuple(
                records[checksum]
                for checksum in match.source_event_checksums
                if checksum in records
            )
            if not source_records:
                raise ValueError("corporate action coverage has no primary record")
            late_source = any(record.received_at > as_of for record in source_records)
            if match.status not in {"confirmed", "confirmed_primary"} or late_source:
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

    @staticmethod
    def _dividend_group_factor(
        matches: tuple[CorporateActionMatch, ...],
        rows: tuple[MarketEvidenceRow, ...],
    ) -> Decimal:
        if not matches or len({item.effective_date for item in matches}) != 1:
            raise ValueError("confirmed dividend economics are invalid")
        cash = Decimal("0")
        for match in matches:
            if (
                match.action_type != "dividend"
                or match.cash is None
                or match.cash <= 0
                or match.currency != "USD"
            ):
                raise ValueError("confirmed dividend economics are invalid")
            cash += match.cash
        prior = tuple(row for row in rows if row.session < matches[0].effective_date)
        if not prior:
            raise ValueError("dividend previous close is unavailable")
        previous_close = Decimal(str(prior[-1].close))
        if previous_close <= cash:
            raise ValueError("confirmed dividend economics are invalid")
        return (previous_close - cash) / previous_close


__all__ = ["AuthoritativeMarketDataService", "IndexDatasetResult", "MarketDatasetResult"]
