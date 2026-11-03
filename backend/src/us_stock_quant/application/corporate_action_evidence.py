from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal

import pandas as pd
from sqlalchemy import select

from us_stock_quant.domain.market_evidence import (
    CorporateActionCandidate,
    CorporateActionMatch,
    CorporateActionRecord,
    CorporateActionSupport,
    SplitAdjustmentCheck,
)
from us_stock_quant.infrastructure.alpaca_sip_provider import EvidenceProviderError
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.market_evidence_repositories import MarketEvidenceRepository
from us_stock_quant.infrastructure.orm import (
    CorporateActionEventORM,
    CorporateActionMatchORM,
    MarketEvidenceReceiptORM,
)
from us_stock_quant.infrastructure.provider_errors import ProviderError

_SPLIT_PRICE_FIELDS = ("open", "high", "low", "close")
_IDENTITY_QUERY_CHUNK = 500
_MATCH_STATUS_PRIORITY = {
    "confirmed": 7,
    "confirmed_primary": 6,
    "conflict": 5,
    "ambiguous": 4,
    "late": 3,
    "incomplete": 2,
    "single_source": 1,
}


def build_split_adjustment_check(
    candidate: CorporateActionCandidate,
    raw: pd.DataFrame,
    adjusted: pd.DataFrame,
    *,
    raw_receipt_id: str,
    adjusted_receipt_id: str,
    observed_at: datetime,
) -> SplitAdjustmentCheck:
    required = {"session", "ticker", *_SPLIT_PRICE_FIELDS}
    if (
        not isinstance(candidate, CorporateActionCandidate)
        or candidate.provider != "alpaca_corporate_actions"
        or candidate.action_type != "split"
        or candidate.ratio is None
        or not isinstance(raw, pd.DataFrame)
        or not isinstance(adjusted, pd.DataFrame)
        or raw.empty
        or adjusted.empty
        or not required <= set(raw)
        or not required <= set(adjusted)
    ):
        raise ValueError("split adjustment evidence is invalid")

    def normalize(frame: pd.DataFrame) -> pd.DataFrame:
        selected = frame.loc[frame["ticker"].astype(str).eq(candidate.ticker)].copy()
        if selected.empty:
            raise ValueError("split adjustment evidence is invalid")
        selected["session"] = pd.to_datetime(selected["session"], errors="raise").dt.date
        if selected["session"].duplicated().any():
            raise ValueError("split adjustment evidence is invalid")
        for field in _SPLIT_PRICE_FIELDS:
            selected[field] = pd.to_numeric(selected[field], errors="raise").astype(float)
            if selected[field].le(0).any():
                raise ValueError("split adjustment evidence is invalid")
        return selected[["session", *_SPLIT_PRICE_FIELDS]]

    try:
        raw_values = normalize(raw)
        adjusted_values = normalize(adjusted)
    except (TypeError, ValueError):
        raise ValueError("split adjustment evidence is invalid") from None
    joined = raw_values.merge(
        adjusted_values,
        on="session",
        how="inner",
        validate="one_to_one",
        suffixes=("_raw", "_adjusted"),
    )
    before = joined.loc[joined["session"].lt(candidate.effective_date)].tail(3)
    after = joined.loc[joined["session"].ge(candidate.effective_date)].head(3)
    if before.empty or after.empty:
        raise ProviderError(
            "Twelve Data split window is incomplete",
            category="point_in_time_incomplete",
            retryable=False,
            provider="twelve_data_bars",
            dataset="us_equity_daily_bars",
        )

    def ratios(frame: pd.DataFrame) -> tuple[float, ...]:
        return tuple(
            float(row[f"{field}_raw"]) / float(row[f"{field}_adjusted"])
            for _index, row in frame.iterrows()
            for field in _SPLIT_PRICE_FIELDS
        )

    before_ratios = ratios(before)
    after_ratios = ratios(after)
    before_median = float(pd.Series(before_ratios).median())
    after_median = float(pd.Series(after_ratios).median())
    inferred = before_median / after_median
    tolerance = 0.001
    stable = all(
        abs(value / median - 1) <= tolerance
        for values, median in (
            (before_ratios, before_median),
            (after_ratios, after_median),
        )
        for value in values
    )
    expected = float(candidate.ratio)
    if not stable or abs(inferred / expected - 1) > tolerance:
        raise ProviderError(
            "Alpaca split does not match Twelve Data adjustment evidence",
            category="evidence_mismatch",
            retryable=False,
            provider="twelve_data_bars",
            dataset="us_equity_daily_bars",
        )
    return SplitAdjustmentCheck.create(
        ticker=candidate.ticker,
        effective_date=candidate.effective_date,
        ratio=candidate.ratio,
        raw_receipt_id=raw_receipt_id,
        adjusted_receipt_id=adjusted_receipt_id,
        observed_at=observed_at,
    )


@dataclass(frozen=True, slots=True)
class CorporateActionProviderFailure:
    provider: str
    code: str
    retryable: bool


@dataclass(frozen=True, slots=True)
class CorporateActionCoverage:
    matches: tuple[CorporateActionMatch, ...]
    formal_available: bool
    records: tuple[CorporateActionRecord, ...] = ()
    receipt_ids: tuple[str, ...] = ()
    provider_failures: tuple[CorporateActionProviderFailure, ...] = ()
    receipt_by_provider: tuple[tuple[str, str], ...] = ()
    received_at: datetime | None = None


def _aware(value: datetime) -> datetime:
    if type(value) is not datetime or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("corporate action as-of timestamp is invalid")
    return value.astimezone(UTC)


class CorporateActionEvidenceService:
    def __init__(
        self,
        database: Database,
        *,
        receipt_repository: MarketEvidenceRepository | None = None,
        alpaca_provider: object | None = None,
        massive_provider: object | None = None,
        fail_before_commit: Callable[[], None] | None = None,
    ) -> None:
        self.database = database
        self.receipt_repository = receipt_repository
        self.alpaca_provider = alpaca_provider
        self.massive_provider = massive_provider
        self._fail_before_commit = fail_before_commit

    def refresh(
        self,
        *,
        symbols: tuple[str, ...],
        start: date,
        end: date,
        alpaca: object | None = None,
        twelve_split_checks: tuple[SplitAdjustmentCheck, ...] = (),
        support_records: tuple[CorporateActionSupport, ...] = (),
        split_check_builder: (
            Callable[
                [tuple[CorporateActionCandidate, ...], datetime],
                tuple[SplitAdjustmentCheck, ...],
            ]
            | None
        ) = None,
        massive: object | None = None,
    ) -> CorporateActionCoverage:
        if massive is None:
            return self._refresh_formal(
                symbols=symbols,
                start=start,
                end=end,
                alpaca=alpaca,
                twelve_split_checks=twelve_split_checks,
                support_records=support_records,
                split_check_builder=split_check_builder,
            )
        if twelve_split_checks or support_records or split_check_builder is not None:
            raise ValueError("corporate action evidence modes cannot be mixed")
        return self._refresh_legacy_v1(
            symbols=symbols,
            start=start,
            end=end,
            alpaca=alpaca,
            massive=massive,
        )

    def _refresh_formal(
        self,
        *,
        symbols: tuple[str, ...],
        start: date,
        end: date,
        alpaca: object | None,
        twelve_split_checks: tuple[SplitAdjustmentCheck, ...],
        support_records: tuple[CorporateActionSupport, ...],
        split_check_builder: (
            Callable[
                [tuple[CorporateActionCandidate, ...], datetime],
                tuple[SplitAdjustmentCheck, ...],
            ]
            | None
        ),
    ) -> CorporateActionCoverage:
        normalized = tuple(sorted({symbol.strip().upper().replace(".", "-") for symbol in symbols}))
        if not normalized or type(start) is not date or type(end) is not date or start > end:
            raise ValueError("corporate action refresh scope is invalid")
        alpaca_source = alpaca or self.alpaca_provider
        fetch = getattr(alpaca_source, "fetch", None)
        if not callable(fetch):
            raise ValueError("corporate action provider is invalid")
        try:
            alpaca_capture = fetch(symbols=normalized, start=start, end=end)
        except EvidenceProviderError as error:
            return CorporateActionCoverage(
                (),
                False,
                provider_failures=(
                    CorporateActionProviderFailure(
                        "alpaca_corporate_actions", error.code, error.retryable
                    ),
                ),
            )
        request = getattr(alpaca_capture, "request", None)
        if request is None or getattr(request, "provider", None) != "alpaca_corporate_actions":
            raise ValueError("corporate action provider identity is invalid")
        captures = [alpaca_capture]
        if self.massive_provider is not None:
            secondary_fetch = getattr(self.massive_provider, "fetch", None)
            if not callable(secondary_fetch):
                raise ValueError("corporate action provider is invalid")
            try:
                massive_capture = secondary_fetch(
                    symbols=normalized,
                    start=start,
                    end=end,
                )
            except EvidenceProviderError as error:
                return CorporateActionCoverage(
                    (),
                    False,
                    provider_failures=(
                        CorporateActionProviderFailure(
                            "massive_corporate_actions", error.code, error.retryable
                        ),
                    ),
                )
            secondary_request = getattr(massive_capture, "request", None)
            if (
                secondary_request is None
                or getattr(secondary_request, "provider", None) != "massive_corporate_actions"
            ):
                raise ValueError("corporate action provider identity is invalid")
            captures.append(massive_capture)
        if self.receipt_repository is None:
            raise ValueError("captured corporate actions require a receipt repository")
        receipts = tuple(self.receipt_repository.capture_raw(item) for item in captures)
        receipt_ids = {
            item.request.provider: receipt.id
            for item, receipt in zip(captures, receipts, strict=True)
        }
        candidates = tuple(alpaca_capture.items)
        massive_candidates = () if len(captures) == 1 else tuple(captures[1].items)
        if split_check_builder is not None:
            if twelve_split_checks:
                raise ValueError("split adjustment evidence modes cannot be mixed")
            twelve_split_checks = split_check_builder(candidates, alpaca_capture.received_at)
        coverage = self.persist(
            alpaca=candidates,
            massive_confirmations=massive_candidates,
            twelve_split_checks=twelve_split_checks,
            support_records=support_records,
            receipt_ids=receipt_ids,
            as_of=max(item.received_at for item in captures),
        )
        return CorporateActionCoverage(
            matches=coverage.matches,
            formal_available=coverage.formal_available,
            records=coverage.records,
            receipt_ids=coverage.receipt_ids,
            receipt_by_provider=coverage.receipt_by_provider,
            received_at=max(item.received_at for item in captures),
        )

    def _refresh_legacy_v1(
        self,
        *,
        symbols: tuple[str, ...],
        start: date,
        end: date,
        alpaca: object | None,
        massive: object,
    ) -> CorporateActionCoverage:
        normalized = tuple(sorted({symbol.strip().upper().replace(".", "-") for symbol in symbols}))
        if not normalized or type(start) is not date or type(end) is not date or start > end:
            raise ValueError("corporate action refresh scope is invalid")
        captures = []
        failures: list[CorporateActionProviderFailure] = []
        providers = (
            ("alpaca_corporate_actions", alpaca or self.alpaca_provider),
            ("massive_corporate_actions", massive or self.massive_provider),
        )
        for provider_name, provider in providers:
            fetch = getattr(provider, "fetch", None)
            if not callable(fetch):
                raise ValueError("corporate action provider is invalid")
            try:
                captured = fetch(symbols=normalized, start=start, end=end)
            except EvidenceProviderError as error:
                failures.append(
                    CorporateActionProviderFailure(provider_name, error.code, error.retryable)
                )
                continue
            request = getattr(captured, "request", None)
            if request is not None and getattr(request, "provider", None) != provider_name:
                raise ValueError("corporate action provider identity is invalid")
            captures.append(captured)
        items = tuple(
            item
            for captured in captures
            for item in (captured.items if hasattr(captured, "items") else captured)
        )
        if self.receipt_repository is None or any(
            not hasattr(item, "request") for item in captures
        ):
            if not items:
                return CorporateActionCoverage((), False, provider_failures=tuple(failures))
            raise ValueError(
                "captured corporate actions must be persisted with raw receipt identities"
            )
        if not captures:
            return CorporateActionCoverage((), False, provider_failures=tuple(failures))
        receipts = tuple(self.receipt_repository.capture_raw(captured) for captured in captures)
        by_provider = {
            captured.request.provider: receipt.id
            for captured, receipt in zip(captures, receipts, strict=True)
        }
        candidates = {captured.request.provider: tuple(captured.items) for captured in captures}
        coverage = self.persist(
            alpaca=candidates.get("alpaca_corporate_actions", ()),
            massive=candidates.get("massive_corporate_actions", ()),
            receipt_ids=by_provider,
            as_of=max(captured.received_at for captured in captures),
        )
        return CorporateActionCoverage(
            coverage.matches,
            coverage.formal_available,
            coverage.records,
            coverage.receipt_ids,
            tuple(failures),
            tuple(sorted(by_provider.items())),
            max(captured.received_at for captured in captures),
        )

    def persist(
        self,
        *,
        alpaca: tuple[CorporateActionCandidate, ...],
        as_of: datetime,
        receipt_ids: dict[str, str],
        twelve_split_checks: tuple[SplitAdjustmentCheck, ...] | None = None,
        support_records: tuple[CorporateActionSupport, ...] | None = None,
        massive: tuple[CorporateActionCandidate, ...] | None = None,
        massive_confirmations: tuple[CorporateActionCandidate, ...] | None = None,
    ) -> CorporateActionCoverage:
        if massive is not None:
            if (
                twelve_split_checks is not None
                or support_records is not None
                or massive_confirmations is not None
            ):
                raise ValueError("corporate action evidence modes cannot be mixed")
            return self._persist_legacy_v1(
                alpaca=alpaca,
                massive=massive,
                receipt_ids=receipt_ids,
                as_of=as_of,
            )
        return self._persist_formal(
            alpaca=alpaca,
            massive=massive_confirmations or (),
            twelve_split_checks=twelve_split_checks or (),
            support_records=support_records or (),
            receipt_ids=receipt_ids,
            as_of=as_of,
        )

    def _persist_formal(
        self,
        *,
        alpaca: tuple[CorporateActionCandidate, ...],
        massive: tuple[CorporateActionCandidate, ...] = (),
        twelve_split_checks: tuple[SplitAdjustmentCheck, ...],
        support_records: tuple[CorporateActionSupport, ...],
        receipt_ids: dict[str, str],
        as_of: datetime,
    ) -> CorporateActionCoverage:
        cutoff = _aware(as_of)
        if (
            not isinstance(alpaca, tuple)
            or not isinstance(massive, tuple)
            or not isinstance(twelve_split_checks, tuple)
            or not isinstance(support_records, tuple)
            or any(
                not isinstance(item, CorporateActionCandidate)
                or item.provider != "alpaca_corporate_actions"
                for item in alpaca
            )
            or any(
                not isinstance(item, CorporateActionCandidate)
                or item.provider != "massive_corporate_actions"
                for item in massive
            )
            or any(not isinstance(item, SplitAdjustmentCheck) for item in twelve_split_checks)
            or any(not isinstance(item, CorporateActionSupport) for item in support_records)
        ):
            raise ValueError("corporate action candidates are invalid")
        if (
            set(receipt_ids)
            - {
                "alpaca_corporate_actions",
                "massive_corporate_actions",
            }
            or (alpaca and "alpaca_corporate_actions" not in receipt_ids)
            or (massive and "massive_corporate_actions" not in receipt_ids)
        ):
            raise ValueError("corporate action receipt identities are invalid")
        if not alpaca and not massive:
            return CorporateActionCoverage(
                matches=(),
                formal_available=bool(receipt_ids),
                receipt_ids=tuple(sorted(receipt_ids.values())),
                receipt_by_provider=tuple(sorted(receipt_ids.items())),
                received_at=cutoff,
            )

        proposed_records = tuple(
            sorted(
                (
                    CorporateActionRecord.from_candidate(
                        candidate,
                        receipt_id=receipt_ids[candidate.provider],
                    )
                    for candidate in (*alpaca, *massive)
                ),
                key=lambda item: (
                    item.ticker,
                    item.effective_date,
                    item.action_type,
                    item.checksum,
                ),
            )
        )
        identities = {(record.provider, record.provider_event_id) for record in proposed_records}
        if len(identities) != len(proposed_records):
            raise ValueError("corporate action provider event identities are ambiguous")
        existing_by_identity = self._existing_records_by_identity(proposed_records)
        resolved_records: list[CorporateActionRecord] = []
        for proposed in proposed_records:
            existing = existing_by_identity.get((proposed.provider, proposed.provider_event_id))
            if existing is None:
                resolved_records.append(proposed)
            elif self._event_economics(existing) != self._event_economics(proposed):
                raise ValueError("immutable corporate action event conflict")
            else:
                resolved_records.append(existing)
        records = tuple(resolved_records)
        grouped: dict[tuple[str, str, date], list[CorporateActionRecord]] = defaultdict(list)
        for record in records:
            grouped[(record.ticker, record.action_type, record.effective_date)].append(record)
        checks: dict[tuple[str, date], list[SplitAdjustmentCheck]] = defaultdict(list)
        for check in twelve_split_checks:
            checks[(check.ticker, check.effective_date)].append(check)

        matches: list[CorporateActionMatch] = []
        for key in sorted(grouped):
            group = tuple(sorted(grouped[key], key=lambda item: item.checksum))
            primary = group[0]
            attached_support = tuple(
                sorted(
                    item.checksum
                    for item in support_records
                    if item.ticker == primary.ticker
                    and item.action_type == primary.action_type
                    and item.available_at <= cutoff
                    and item.effective_date in {None, primary.effective_date}
                )
            )
            if primary.action_type == "dividend" and "massive_corporate_actions" in receipt_ids:
                matches.extend(self._dual_source_dividend_matches(group, cutoff=cutoff))
                continue
            supporting = tuple(
                sorted({*attached_support, *(record.checksum for record in group[1:])})
            )
            economics = {(record.ratio, record.cash, record.currency) for record in group}
            if len(economics) != 1:
                status = "ambiguous"
            elif any(record.received_at > cutoff for record in group):
                status = "late"
            elif primary.action_type == "dividend":
                status = "confirmed_primary" if primary.currency == "USD" else "incomplete"
            else:
                split_checks = tuple(
                    sorted(
                        checks.get((primary.ticker, primary.effective_date), ()),
                        key=lambda item: item.checksum,
                    )
                )
                supporting = tuple(sorted({*supporting, *(item.checksum for item in split_checks)}))
                if not split_checks:
                    # Twelve Data is an optional adjustment cross-check. A complete,
                    # point-in-time Alpaca corporate-action record remains usable as
                    # primary evidence when that optional source is not configured.
                    status = "confirmed_primary"
                elif len(split_checks) != 1:
                    status = "ambiguous"
                elif split_checks[0].observed_at > cutoff:
                    status = "late"
                elif split_checks[0].ratio != primary.ratio:
                    status = "conflict"
                else:
                    status = "confirmed"
            matches.append(
                CorporateActionMatch.from_primary(
                    status=status,  # type: ignore[arg-type]
                    record=primary,
                    supporting_checksums=supporting,
                )
            )
        ordered_matches = tuple(
            sorted(
                matches,
                key=lambda item: (
                    item.ticker,
                    item.effective_date,
                    item.action_type,
                    Decimal("0") if item.cash is None else item.cash,
                    item.checksum,
                ),
            )
        )

        with self.database.session_factory.begin() as session:
            # Corporate-action refreshes can persist tens of thousands of rows while
            # the quote hub writes in the background.  Reserve SQLite's single writer
            # before the first receipt read so the transaction cannot lose a deferred
            # read-to-write race midway through an otherwise atomic publication.
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            for provider, receipt_id in receipt_ids.items():
                receipt = session.get(MarketEvidenceReceiptORM, receipt_id)
                if receipt is None or receipt.provider != provider:
                    raise ValueError("corporate action receipt authority is invalid")
            for record in records:
                existing = session.get(CorporateActionEventORM, record.checksum)
                values = self._event_values(record)
                if existing is None:
                    session.add(CorporateActionEventORM(**values))
                elif not self._stored_values_match(existing, values):
                    raise ValueError("immutable corporate action event conflict")
            for match in ordered_matches:
                existing = session.get(CorporateActionMatchORM, match.checksum)
                values = self._match_values(match, cutoff)
                if existing is None:
                    session.add(CorporateActionMatchORM(**values))
                elif not self._stored_values_match(
                    existing,
                    {key: value for key, value in values.items() if key != "created_at"},
                ):
                    raise ValueError("immutable corporate action match conflict")
            session.flush()
            if self._fail_before_commit is not None:
                self._fail_before_commit()
        return CorporateActionCoverage(
            matches=ordered_matches,
            formal_available=all(
                item.status in {"confirmed", "confirmed_primary"} for item in ordered_matches
            ),
            records=records,
            receipt_ids=tuple(sorted(receipt_ids.values())),
            receipt_by_provider=tuple(sorted(receipt_ids.items())),
            received_at=cutoff,
        )

    @staticmethod
    def _dual_source_dividend_matches(
        records: tuple[CorporateActionRecord, ...],
        *,
        cutoff: datetime,
    ) -> tuple[CorporateActionMatch, ...]:
        alpaca_by_cash: dict[Decimal, list[CorporateActionRecord]] = defaultdict(list)
        massive_by_cash: dict[Decimal, list[CorporateActionRecord]] = defaultdict(list)
        for record in records:
            if record.action_type != "dividend" or record.cash is None:
                raise ValueError("corporate action dividend evidence is invalid")
            if record.provider == "alpaca_corporate_actions":
                alpaca_by_cash[record.cash].append(record)
            elif record.provider == "massive_corporate_actions":
                massive_by_cash[record.cash].append(record)
            else:
                raise ValueError("corporate action dividend evidence is invalid")
        matches: list[CorporateActionMatch] = []
        for cash in sorted({*alpaca_by_cash, *massive_by_cash}):
            primaries = sorted(alpaca_by_cash.get(cash, ()), key=lambda item: item.checksum)
            confirmations = sorted(massive_by_cash.get(cash, ()), key=lambda item: item.checksum)
            pair_count = min(len(primaries), len(confirmations))
            for primary, confirmation in zip(
                primaries[:pair_count], confirmations[:pair_count], strict=True
            ):
                if primary.received_at > cutoff or confirmation.received_at > cutoff:
                    matches.append(
                        CorporateActionMatch.from_primary(
                            status="late",
                            record=primary,
                            supporting_checksums=(confirmation.checksum,),
                        )
                    )
                    continue
                try:
                    matches.append(CorporateActionMatch.confirmed_dividend(primary, confirmation))
                except ValueError:
                    matches.append(
                        CorporateActionMatch.from_primary(
                            status="conflict",
                            record=primary,
                            supporting_checksums=(confirmation.checksum,),
                        )
                    )
            for unmatched in (*primaries[pair_count:], *confirmations[pair_count:]):
                matches.append(
                    CorporateActionMatch.from_primary(
                        status="late" if unmatched.received_at > cutoff else "incomplete",
                        record=unmatched,
                    )
                )
        return tuple(matches)

    def _persist_legacy_v1(
        self,
        *,
        alpaca: tuple[CorporateActionCandidate, ...],
        massive: tuple[CorporateActionCandidate, ...],
        receipt_ids: dict[str, str],
        as_of: datetime,
    ) -> CorporateActionCoverage:
        cutoff = _aware(as_of)
        if not isinstance(alpaca, tuple) or not isinstance(massive, tuple):
            raise ValueError("corporate action candidates are invalid")
        candidates = tuple((*alpaca, *massive))
        if any(not isinstance(item, CorporateActionCandidate) for item in candidates):
            raise ValueError("corporate action candidates are invalid")
        expected_receipts = {"alpaca_corporate_actions", "massive_corporate_actions"}
        candidate_providers = {item.provider for item in candidates}
        if (
            not receipt_ids
            or not set(receipt_ids).issubset(expected_receipts)
            or not candidate_providers.issubset(receipt_ids)
        ):
            raise ValueError("corporate action receipt identities are invalid")

        proposed_records = tuple(
            sorted(
                (
                    CorporateActionRecord.from_candidate(
                        item, receipt_id=receipt_ids[item.provider]
                    )
                    for item in candidates
                ),
                key=lambda item: (
                    item.ticker,
                    item.effective_date,
                    item.action_type,
                    item.provider,
                    item.checksum,
                ),
            )
        )
        existing_by_identity = self._existing_records_by_identity(proposed_records)
        resolved_records: list[CorporateActionRecord] = []
        for proposed in proposed_records:
            existing = existing_by_identity.get((proposed.provider, proposed.provider_event_id))
            if existing is None:
                resolved_records.append(proposed)
                continue
            if self._event_economics(existing) != self._event_economics(proposed):
                raise ValueError("immutable corporate action event conflict")
            resolved_records.append(existing)
        records = tuple(resolved_records)
        grouped: dict[tuple[str, str, date], list[CorporateActionRecord]] = defaultdict(list)
        for record in records:
            grouped[(record.ticker, record.action_type, record.effective_date)].append(record)
        matches: list[CorporateActionMatch] = []
        for key in sorted(grouped):
            group = tuple(sorted(grouped[key], key=lambda item: (item.provider, item.checksum)))
            providers = [item.provider for item in group]
            economics = {
                (
                    item.record_date,
                    item.payable_date,
                    item.ratio,
                    item.cash,
                    item.currency,
                )
                for item in group
            }
            if len(providers) != len(set(providers)) or len(group) > 2:
                status = "ambiguous"
            elif any(item.received_at > cutoff for item in group):
                status = "late"
            elif len(group) == 1:
                status = "single_source"
            elif len(economics) != 1:
                status = "conflict"
            else:
                status = "confirmed"
            matches.append(CorporateActionMatch.create(status, group))
        ordered_matches = tuple(
            sorted(matches, key=lambda item: (item.ticker, item.effective_date, item.action_type))
        )

        with self.database.session_factory.begin() as session:
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            for provider, receipt_id in receipt_ids.items():
                receipt = session.get(MarketEvidenceReceiptORM, receipt_id)
                if receipt is None or receipt.provider != provider:
                    raise ValueError("corporate action receipt authority is invalid")
            for record in records:
                existing = session.get(CorporateActionEventORM, record.checksum)
                values = self._event_values(record)
                if existing is None:
                    session.add(CorporateActionEventORM(**values))
                elif not self._stored_values_match(existing, values):
                    raise ValueError("immutable corporate action event conflict")
            for match in ordered_matches:
                existing = session.get(CorporateActionMatchORM, match.checksum)
                values = self._match_values(match, cutoff)
                if existing is None:
                    session.add(CorporateActionMatchORM(**values))
                elif not self._stored_values_match(existing, values):
                    raise ValueError("immutable corporate action match conflict")
            session.flush()
            if self._fail_before_commit is not None:
                self._fail_before_commit()
        return CorporateActionCoverage(
            ordered_matches,
            set(receipt_ids) == expected_receipts
            and all(item.status == "confirmed" for item in ordered_matches),
            records,
            tuple(sorted(receipt_ids.values())),
            receipt_by_provider=tuple(sorted(receipt_ids.items())),
            received_at=cutoff,
        )

    def confirmed_coverage(
        self,
        *,
        symbols: tuple[str, ...],
        start: date,
        end: date,
        as_of: datetime,
    ) -> CorporateActionCoverage:
        normalized = tuple(sorted({symbol.strip().upper().replace(".", "-") for symbol in symbols}))
        cutoff = _aware(as_of)
        if not normalized or type(start) is not date or type(end) is not date or start > end:
            raise ValueError("corporate action coverage scope is invalid")
        with self.database.session_factory() as session:
            match_rows: list[CorporateActionMatchORM] = []
            for offset in range(0, len(normalized), _IDENTITY_QUERY_CHUNK):
                match_rows.extend(
                    session.scalars(
                        select(CorporateActionMatchORM)
                        .where(
                            CorporateActionMatchORM.ticker.in_(
                                normalized[offset : offset + _IDENTITY_QUERY_CHUNK]
                            ),
                            CorporateActionMatchORM.effective_date >= start,
                            CorporateActionMatchORM.effective_date <= end,
                            CorporateActionMatchORM.created_at <= cutoff,
                        )
                        .order_by(
                            CorporateActionMatchORM.ticker,
                            CorporateActionMatchORM.effective_date,
                            CorporateActionMatchORM.action_type,
                        )
                    ).all()
                )
            grouped_rows: dict[tuple[str, str, date], list[CorporateActionMatchORM]] = defaultdict(
                list
            )
            for row in match_rows:
                grouped_rows[(row.ticker, row.action_type, row.effective_date)].append(row)
            selected_rows: list[CorporateActionMatchORM] = []
            for key in sorted(grouped_rows):
                claimed_sources: set[str] = set()
                for row in sorted(
                    grouped_rows[key],
                    key=lambda item: (
                        item.created_at,
                        len(item.source_event_checksums_json),
                        _MATCH_STATUS_PRIORITY[item.status],
                        item.checksum,
                    ),
                    reverse=True,
                ):
                    sources = set(row.source_event_checksums_json)
                    if sources & claimed_sources:
                        continue
                    selected_rows.append(row)
                    claimed_sources.update(sources)
            match_rows = selected_rows
            event_checksums = tuple(
                sorted(
                    {checksum for row in match_rows for checksum in row.source_event_checksums_json}
                )
            )
            event_rows: list[CorporateActionEventORM] = []
            for offset in range(0, len(event_checksums), _IDENTITY_QUERY_CHUNK):
                event_rows.extend(
                    session.scalars(
                        select(CorporateActionEventORM).where(
                            CorporateActionEventORM.checksum.in_(
                                event_checksums[offset : offset + _IDENTITY_QUERY_CHUNK]
                            )
                        )
                    ).all()
                )
        records = tuple(
            sorted(
                (self._domain_record(row) for row in event_rows),
                key=lambda item: (
                    item.ticker,
                    item.effective_date,
                    item.action_type,
                    item.provider,
                    item.checksum,
                ),
            )
        )
        record_by_checksum = {record.checksum: record for record in records}
        matches: list[CorporateActionMatch] = []
        for row in match_rows:
            sources = tuple(
                record_by_checksum[item]
                for item in row.source_event_checksums_json
                if item in record_by_checksum
            )
            if not sources:
                raise ValueError("corporate action match authority is invalid")
            primary = min(sources, key=lambda item: item.checksum)
            by_provider = {source.provider: source for source in sources}
            if (
                row.status == "confirmed"
                and row.action_type == "dividend"
                and set(by_provider) == {"alpaca_corporate_actions", "massive_corporate_actions"}
            ):
                restored = CorporateActionMatch.confirmed_dividend(
                    by_provider["alpaca_corporate_actions"],
                    by_provider["massive_corporate_actions"],
                )
            else:
                restored = CorporateActionMatch.from_primary(
                    status=row.status,
                    record=primary,
                    supporting_checksums=tuple(
                        item for item in row.source_event_checksums_json if item != primary.checksum
                    ),
                )
            if restored.checksum != row.checksum:
                if row.status == "confirmed_primary":
                    raise ValueError("corporate action match authority is invalid")
                restored = CorporateActionMatch.create(row.status, sources)  # type: ignore[arg-type]
            if restored.checksum != row.checksum:
                raise ValueError("corporate action match authority is invalid")
            matches.append(restored)
        receipt_ids = tuple(sorted({record.receipt_id for record in records}))
        receipt_by_provider = tuple(
            sorted({(record.provider, record.receipt_id) for record in records})
        )
        ordered_matches = tuple(
            sorted(
                matches,
                key=lambda item: (
                    item.ticker,
                    item.effective_date,
                    item.action_type,
                    Decimal("0") if item.cash is None else item.cash,
                    item.checksum,
                ),
            )
        )
        return CorporateActionCoverage(
            ordered_matches,
            bool(matches)
            and all(item.status in {"confirmed", "confirmed_primary"} for item in matches),
            records,
            receipt_ids,
            receipt_by_provider=receipt_by_provider,
            received_at=cutoff,
        )

    def _existing_records_by_identity(
        self,
        records: tuple[CorporateActionRecord, ...],
    ) -> dict[tuple[str, str], CorporateActionRecord]:
        identities: dict[str, set[str]] = defaultdict(set)
        for record in records:
            identities[record.provider].add(record.provider_event_id)
        rows: list[CorporateActionEventORM] = []
        with self.database.session_factory() as session:
            for provider in sorted(identities):
                event_ids = sorted(identities[provider])
                for offset in range(0, len(event_ids), _IDENTITY_QUERY_CHUNK):
                    rows.extend(
                        session.scalars(
                            select(CorporateActionEventORM).where(
                                CorporateActionEventORM.provider == provider,
                                CorporateActionEventORM.provider_event_id.in_(
                                    event_ids[offset : offset + _IDENTITY_QUERY_CHUNK]
                                ),
                            )
                        ).all()
                    )
        return {(row.provider, row.provider_event_id): self._domain_record(row) for row in rows}

    @staticmethod
    def _event_economics(record: CorporateActionRecord) -> tuple[object, ...]:
        return (
            record.provider,
            record.provider_event_id,
            record.ticker,
            record.action_type,
            record.declaration_date,
            record.effective_date,
            record.record_date,
            record.payable_date,
            record.ratio,
            record.cash,
            record.currency,
        )

    @staticmethod
    def _domain_record(row: CorporateActionEventORM) -> CorporateActionRecord:
        common = {
            "provider": row.provider,
            "provider_event_id": row.provider_event_id,
            "ticker": row.ticker,
            "declaration_date": row.declaration_date,
            "effective_date": row.effective_date,
            "record_date": row.record_date,
            "payable_date": row.payable_date,
            "received_at": (
                row.received_at.replace(tzinfo=UTC)
                if row.received_at.tzinfo is None or row.received_at.utcoffset() is None
                else row.received_at.astimezone(UTC)
            ),
            "receipt_id": row.receipt_id,
        }
        if row.action_type == "split" and row.ratio is not None:
            restored = CorporateActionRecord.split(ratio=Decimal(row.ratio), **common)
        elif row.action_type == "dividend" and row.cash is not None:
            restored = CorporateActionRecord.dividend(
                cash=Decimal(row.cash), currency=row.currency, **common
            )
        else:
            raise ValueError("corporate action event authority is invalid")
        if restored.checksum != row.checksum:
            raise ValueError("corporate action event authority is invalid")
        return restored

    @staticmethod
    def _stored_values_match(row: object, values: dict[str, object]) -> bool:
        for key, expected in values.items():
            actual = getattr(row, key)
            if isinstance(expected, datetime):
                if not isinstance(actual, datetime):
                    return False
                observed = (
                    actual.replace(tzinfo=UTC)
                    if actual.tzinfo is None or actual.utcoffset() is None
                    else actual.astimezone(UTC)
                )
                if observed != _aware(expected):
                    return False
            elif actual != expected:
                return False
        return True

    @staticmethod
    def _event_values(record: CorporateActionRecord) -> dict[str, object]:
        return {
            "checksum": record.checksum,
            "receipt_id": record.receipt_id,
            "provider": record.provider,
            "provider_event_id": record.provider_event_id,
            "ticker": record.ticker,
            "action_type": record.action_type,
            "declaration_date": record.declaration_date,
            "effective_date": record.effective_date,
            "record_date": record.record_date,
            "payable_date": record.payable_date,
            "ratio": None if record.ratio is None else str(record.ratio),
            "cash": None if record.cash is None else str(record.cash),
            "currency": record.currency,
            "received_at": record.received_at,
        }

    @staticmethod
    def _match_values(match: CorporateActionMatch, created_at: datetime) -> dict[str, object]:
        return {
            "checksum": match.checksum,
            "ticker": match.ticker,
            "action_type": match.action_type,
            "effective_date": match.effective_date,
            "status": match.status,
            "ratio": None if match.ratio is None else str(match.ratio),
            "cash": None if match.cash is None else str(match.cash),
            "currency": match.currency,
            "source_event_checksums_json": list(match.source_event_checksums),
            "created_at": created_at,
        }


__all__ = [
    "CorporateActionCoverage",
    "CorporateActionEvidenceService",
    "CorporateActionProviderFailure",
    "build_split_adjustment_check",
]
