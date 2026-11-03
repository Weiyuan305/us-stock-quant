from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pandas as pd
import pytest

from us_stock_quant.application.authoritative_market_data import (
    AuthoritativeMarketDataService,
)
from us_stock_quant.application.corporate_action_evidence import (
    CorporateActionCoverage,
    CorporateActionProviderFailure,
)
from us_stock_quant.application.market_reconciliation import MarketEvidenceReconciler
from us_stock_quant.domain.data_authority import DataUsageGrant
from us_stock_quant.domain.data_bootstrap import BootstrapTask, SourceReceipt
from us_stock_quant.domain.market_evidence import (
    CorporateActionCandidate,
    CorporateActionMatch,
    CorporateActionRecord,
    EvidenceReceipt,
    EvidenceRequest,
    MarketEvidenceRow,
)
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.infrastructure.alpaca_sip_provider import EvidenceProviderError
from us_stock_quant.infrastructure.provider_errors import ProviderError
from us_stock_quant.infrastructure.twelve_data_history_provider import normalized_frame_records

AS_OF = datetime(2026, 1, 7, 12, tzinfo=UTC)
START = date(2026, 1, 2)
END = date(2026, 1, 6)


def _row(
    session: date,
    ticker: str,
    *,
    open_price: float,
    close: float,
) -> MarketEvidenceRow:
    return MarketEvidenceRow.daily_bar(
        session=session,
        ticker=ticker,
        open=open_price,
        high=max(open_price, close) + 1,
        low=min(open_price, close) - 1,
        close=close,
        volume=1_000_000,
        trade_count=10_000,
        vwap=(open_price + close) / 2,
        available_at=AS_OF,
    )


def _scaled_rows(
    rows: tuple[MarketEvidenceRow, ...],
    factors: dict[tuple[str, date], Decimal],
) -> tuple[MarketEvidenceRow, ...]:
    result: list[MarketEvidenceRow] = []
    for row in rows:
        factor = factors.get((row.ticker, row.session), Decimal("1"))
        scale = float(factor)
        result.append(
            MarketEvidenceRow.daily_bar(
                session=row.session,
                ticker=row.ticker,
                open=row.open * scale,
                high=row.high * scale,
                low=row.low * scale,
                close=row.close * scale,
                volume=row.volume,
                trade_count=row.trade_count,
                vwap=row.vwap * scale,
                available_at=row.available_at,
            )
        )
    return tuple(result)


def _records(
    *,
    action_type: str,
    ticker: str = "ABC",
) -> tuple[CorporateActionRecord, CorporateActionRecord]:
    common = {
        "ticker": ticker,
        "declaration_date": date(2025, 12, 15),
        "effective_date": date(2026, 1, 6),
        "record_date": date(2026, 1, 6),
        "payable_date": date(2026, 1, 6),
        "received_at": AS_OF,
    }
    if action_type == "split":
        return (
            CorporateActionRecord.split(
                provider="alpaca_corporate_actions",
                provider_event_id="alpaca-split",
                ratio=Decimal("2"),
                receipt_id="a" * 64,
                **common,
            ),
            CorporateActionRecord.split(
                provider="massive_corporate_actions",
                provider_event_id="massive-split",
                ratio=Decimal("2"),
                receipt_id="b" * 64,
                **common,
            ),
        )
    return (
        CorporateActionRecord.dividend(
            provider="alpaca_corporate_actions",
            provider_event_id="alpaca-dividend",
            cash=Decimal("1"),
            currency="USD",
            receipt_id="a" * 64,
            **common,
        ),
        CorporateActionRecord.dividend(
            provider="massive_corporate_actions",
            provider_event_id="massive-dividend",
            cash=Decimal("1"),
            currency="USD",
            receipt_id="b" * 64,
            **common,
        ),
    )


class Resolver:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.datasets: list[str] = []

    def resolve(self, *, provider, dataset, purpose, now):  # type: ignore[no-untyped-def]
        assert dataset in {
            "us_equity_daily_bars",
            "us_index_daily_bars",
            "us_equity_corporate_actions",
        }
        assert now == AS_OF
        self.calls.append((provider, purpose))
        self.datasets.append(dataset)
        return DataUsageGrant.create(
            provider=provider,
            dataset=dataset,
            license_attestation_id=("c" if provider == "alpaca_sip" else "d") * 64,
            permissions=("live_decision", "raw_storage", "derived_storage"),
            expires_at=datetime(2027, 1, 7, tzinfo=UTC),
        )


class Evidence:
    def __init__(
        self,
        rows: tuple[MarketEvidenceRow, ...],
        *,
        adjusted_rows: tuple[MarketEvidenceRow, ...] | None = None,
        secondary_rows: tuple[MarketEvidenceRow, ...] | None = None,
        secondary_received_at: datetime = AS_OF,
        action_receipt_received_at: datetime = AS_OF,
    ) -> None:
        self.rows = {
            ("alpaca_sip", "raw"): rows,
            ("alpaca_sip", "all"): rows if adjusted_rows is None else adjusted_rows,
            ("massive_bars", "raw"): rows if secondary_rows is None else secondary_rows,
            ("cboe_indices", "raw"): rows,
        }
        self.requests: list[EvidenceRequest] = []
        self.receipt_rows: dict[str, tuple[MarketEvidenceRow, ...]] = {}
        self.receipts: dict[str, EvidenceReceipt] = {}
        self.secondary_received_at = secondary_received_at
        self.action_receipt_received_at = action_receipt_received_at

    def capture(
        self,
        request: EvidenceRequest,
        provider=None,  # type: ignore[no-untyped-def]
        *,
        progress=None,  # type: ignore[no-untyped-def]
    ) -> EvidenceReceipt:
        assert (request.provider != "alpaca_sip") is (provider is not None)
        self.requests.append(request)
        if request.provider == "massive_bars" and progress is not None:
            for completed in range(1, len(request.symbols) + 1):
                progress(completed, len(request.symbols))
        selected_rows = self.rows[(request.provider, request.adjustment or "raw")]
        page_character = (
            "e"
            if request.provider == "alpaca_sip" and request.adjustment == "raw"
            else "d"
            if request.provider == "alpaca_sip"
            else "f"
        )
        page_checksums = (page_character * 64,)
        receipt = (
            EvidenceReceipt.create(
                request=request,
                page_checksums=page_checksums,
                rows=selected_rows,
                received_at=(
                    self.secondary_received_at if request.provider == "massive_bars" else AS_OF
                ),
                parser_version="fixture-v1",
            )
            if selected_rows
            else EvidenceReceipt.create_pages(
                request=request,
                page_checksums=page_checksums,
                received_at=AS_OF,
                parser_version="fixture-v1",
            )
        )
        self.receipt_rows[receipt.id] = selected_rows
        self.receipts[receipt.id] = receipt
        return receipt

    def daily_bars(self, receipt_id: str) -> tuple[MarketEvidenceRow, ...]:
        return self.receipt_rows[receipt_id]

    def receipt(self, receipt_id: str):  # type: ignore[no-untyped-def]
        return self.receipts.get(
            receipt_id,
            SimpleNamespace(
                content_checksum=receipt_id,
                page_checksums=(receipt_id,),
                parser_version="fixture-action-v1",
                received_at=self.action_receipt_received_at,
            ),
        )


class Actions:
    def __init__(self, coverage: CorporateActionCoverage) -> None:
        self.coverage = coverage
        self.scope = None

    def refresh(self, *, symbols, start, end, split_check_builder=None):  # type: ignore[no-untyped-def]
        self.scope = (symbols, start, end)
        return self.coverage


class BootstrapRepository:
    def __init__(self, receipts: tuple[SourceReceipt, ...]) -> None:
        self.receipts = {(item.symbol, "none"): item for item in receipts}

    def receipt_for(self, **scope):  # type: ignore[no-untyped-def]
        assert scope["provider"] == "twelve_data_bars"
        assert scope["dataset"] == "us_equity_daily_bars"
        assert scope["parameters"]["interval"] == "1day"
        return self.receipts.get((scope["symbol"], scope["parameters"]["adjust"]))


class BootstrapStore:
    def __init__(self, frames: dict[str, pd.DataFrame]) -> None:
        self.frames = frames

    def load_normalized(self, receipt: SourceReceipt) -> pd.DataFrame:
        return self.frames[receipt.id].copy()


def _bootstrap(
    rows: tuple[MarketEvidenceRow, ...],
) -> tuple[BootstrapRepository, BootstrapStore]:
    receipts: list[SourceReceipt] = []
    frames: dict[str, pd.DataFrame] = {}
    for symbol in sorted({row.ticker for row in rows if not row.ticker.startswith("I:")}):
        selected = tuple(row for row in rows if row.ticker == symbol)
        frame = pd.DataFrame(
            [
                {
                    "session": row.session,
                    "ticker": row.ticker,
                    "open": row.open,
                    "high": row.high,
                    "low": row.low,
                    "close": row.close,
                    "volume": row.volume,
                    "available_at": row.available_at,
                }
                for row in selected
            ]
        )
        task = BootstrapTask.create(
            provider="twelve_data_bars",
            dataset="us_equity_daily_bars",
            symbol=symbol,
            start=START,
            end=END,
            parameters={"adjust": "none", "interval": "1day"},
            priority=0,
            credit_cost=1,
            created_at=AS_OF,
        )
        available_at = max(row.available_at for row in selected)
        receipt = SourceReceipt.create(
            task=task,
            received_at=max(AS_OF, available_at),
            available_at=available_at,
            raw_sha256=canonical_checksum({"symbol": symbol, "kind": "raw"}),
            normalized_sha256=canonical_checksum(normalized_frame_records(frame)),
            parser_version="twelve-daily-v1",
            license_ref="d" * 64,
            row_count=len(frame),
        )
        receipts.append(receipt)
        frames[receipt.id] = frame
    return BootstrapRepository(tuple(receipts)), BootstrapStore(frames)


def _service(
    rows: tuple[MarketEvidenceRow, ...],
    coverage: CorporateActionCoverage,
    *,
    adjusted_rows: tuple[MarketEvidenceRow, ...] | None = None,
    secondary_rows: tuple[MarketEvidenceRow, ...] | None = None,
    secondary_received_at: datetime = AS_OF,
    action_receipt_received_at: datetime = AS_OF,
    clock=lambda: AS_OF,  # type: ignore[no-untyped-def]
) -> tuple[AuthoritativeMarketDataService, Resolver, Evidence, Actions]:
    resolver = Resolver()
    evidence = Evidence(
        rows,
        adjusted_rows=adjusted_rows,
        secondary_rows=secondary_rows,
        secondary_received_at=secondary_received_at,
        action_receipt_received_at=action_receipt_received_at,
    )
    actions = Actions(coverage)
    bootstrap_repository, bootstrap_store = _bootstrap(secondary_rows or rows)
    return (
        AuthoritativeMarketDataService(
            usage_authority=resolver,
            market_evidence=evidence,
            corporate_actions=actions,
            bootstrap_repository=bootstrap_repository,
            bootstrap_evidence_store=bootstrap_store,
            massive_provider=object(),
            index_provider=object(),
            reconciler=MarketEvidenceReconciler(),
            clock=clock,
        ),
        resolver,
        evidence,
        actions,
    )


def test_confirmed_split_and_dividend_create_total_return_adjusted_bars() -> None:
    rows = (
        _row(START, "ABC", open_price=100.0, close=100.0),
        _row(date(2026, 1, 5), "ABC", open_price=100.0, close=100.0),
        _row(END, "ABC", open_price=50.0, close=50.0),
    )
    split = _records(action_type="split")[0]
    dividend = _records(action_type="dividend")[0]
    matches = (
        CorporateActionMatch.from_primary(
            status="confirmed",
            record=split,
            supporting_checksums=("f" * 64,),
        ),
        CorporateActionMatch.from_primary(
            status="confirmed_primary",
            record=dividend,
        ),
    )
    service, resolver, evidence, actions = _service(
        rows,
        CorporateActionCoverage(
            matches=matches,
            formal_available=True,
            records=(split, dividend),
            receipt_ids=("a" * 64,),
            receipt_by_provider=(("alpaca_corporate_actions", "a" * 64),),
            received_at=AS_OF,
        ),
        adjusted_rows=_scaled_rows(
            rows,
            {
                ("ABC", START): Decimal("0.495"),
                ("ABC", date(2026, 1, 5)): Decimal("0.495"),
            },
        ),
        action_receipt_received_at=AS_OF - timedelta(minutes=5),
    )

    result = service.build(
        symbols=("ABC",),
        start=START,
        end=END,
        as_of=AS_OF,
    )

    first = result.bars.sort_values("session").iloc[0]
    assert first["open"] == 100.0
    assert first["adjusted_open"] == pytest.approx(49.5)
    assert first["adjustment_factor"] == pytest.approx(0.495)
    assert result.primary_provider == "alpaca_sip"
    assert result.primary_adjusted_receipt_id != result.primary_receipt_id
    assert result.primary_adjusted_row_count == len(rows)
    assert result.primary_raw_checksum == canonical_checksum(["e" * 64])
    assert result.primary_parser_version == "fixture-v1"
    assert result.primary_received_at == AS_OF
    assert result.exclusions == ()
    assert resolver.calls == [
        ("alpaca_sip", "live_decision"),
        ("alpaca_sip", "raw_storage"),
        ("alpaca_sip", "derived_storage"),
        ("massive_bars", "live_decision"),
        ("massive_bars", "raw_storage"),
        ("massive_bars", "derived_storage"),
        ("alpaca_corporate_actions", "live_decision"),
        ("massive_corporate_actions", "live_decision"),
        ("alpaca_corporate_actions", "raw_storage"),
        ("massive_corporate_actions", "raw_storage"),
    ]
    assert evidence.requests == [
        EvidenceRequest.sip_daily_bars(("ABC",), START, END),
        EvidenceRequest.sip_daily_bars(("ABC",), START, END, adjustment="all"),
        EvidenceRequest.massive_daily_bars(("ABC",), START, END),
    ]
    assert actions.scope == (("ABC",), START, END)
    assert result.bars["row_checksum"].str.fullmatch(r"[0-9a-f]{64}").all()
    assert result.secondary_provider == "massive_bars"
    assert result.secondary_raw_checksum != result.secondary_content_checksum
    assert result.secondary_parser_version == "fixture-v1"
    assert result.secondary_received_at == AS_OF
    assert len(result.secondary_receipt_ids) == 1
    assert result.reconciliation.status_by_symbol == {"ABC": "passed"}
    assert result.evidence_as_of == AS_OF
    assert result.corporate_action_receipts == (("alpaca_corporate_actions", "a" * 64),)
    assert result.corporate_action_row_counts == (("alpaca_corporate_actions", 2),)
    assert result.corporate_action_received_at == AS_OF - timedelta(minutes=5)
    assert result.corporate_action_received_times == (
        ("alpaca_corporate_actions", AS_OF - timedelta(minutes=5)),
    )


def test_same_day_dividends_use_one_additive_cash_adjustment() -> None:
    rows = (
        _row(START, "ABC", open_price=100.0, close=100.0),
        _row(date(2026, 1, 5), "ABC", open_price=100.0, close=100.0),
        _row(END, "ABC", open_price=99.25, close=99.25),
    )

    def record(provider: str, event_id: str, cash: str) -> CorporateActionRecord:
        return CorporateActionRecord.dividend(
            provider=provider,
            provider_event_id=event_id,
            ticker="ABC",
            declaration_date=date(2025, 12, 15),
            effective_date=END,
            record_date=END,
            payable_date=END,
            cash=Decimal(cash),
            currency="USD" if provider == "massive_corporate_actions" else None,
            received_at=AS_OF,
            receipt_id=("a" if provider == "alpaca_corporate_actions" else "b") * 64,
        )

    regular = (
        record("alpaca_corporate_actions", "alpaca-regular", "0.25"),
        record("massive_corporate_actions", "massive-regular", "0.25"),
    )
    special = (
        record("alpaca_corporate_actions", "alpaca-special", "0.50"),
        record("massive_corporate_actions", "massive-special", "0.50"),
    )
    matches = (
        CorporateActionMatch.confirmed_dividend(*regular),
        CorporateActionMatch.confirmed_dividend(*special),
    )
    service, _resolver, _evidence, _actions = _service(
        rows,
        CorporateActionCoverage(
            matches=matches,
            formal_available=True,
            records=(*regular, *special),
            receipt_ids=("a" * 64, "b" * 64),
            receipt_by_provider=(
                ("alpaca_corporate_actions", "a" * 64),
                ("massive_corporate_actions", "b" * 64),
            ),
            received_at=AS_OF,
        ),
        adjusted_rows=_scaled_rows(
            rows,
            {
                ("ABC", START): Decimal("0.9925"),
                ("ABC", date(2026, 1, 5)): Decimal("0.9925"),
            },
        ),
        action_receipt_received_at=AS_OF - timedelta(minutes=5),
    )

    result = service.build(symbols=("ABC",), start=START, end=END, as_of=AS_OF)

    first = result.bars.sort_values("session").iloc[0]
    assert first["adjustment_factor"] == pytest.approx(0.9925)
    assert first["adjusted_close"] == pytest.approx(99.25)


def test_massive_verification_is_bounded_to_two_years_and_explicit_symbols() -> None:
    old_session = date(2023, 1, 3)
    recent_session = date(2025, 1, 6)
    long_end = date(2026, 1, 6)
    primary_rows = (
        _row(old_session, "ABC", open_price=80.0, close=81.0),
        _row(recent_session, "ABC", open_price=100.0, close=101.0),
        _row(recent_session, "MSFT", open_price=200.0, close=201.0),
    )
    secondary_rows = (primary_rows[1],)
    coverage = CorporateActionCoverage(
        matches=(),
        formal_available=True,
        receipt_ids=("a" * 64,),
        receipt_by_provider=(("alpaca_corporate_actions", "a" * 64),),
        received_at=AS_OF,
    )
    service, _, evidence, _ = _service(
        primary_rows,
        coverage,
        secondary_rows=secondary_rows,
    )

    result = service.build(
        symbols=("ABC", "MSFT"),
        verification_symbols=("ABC",),
        start=old_session,
        end=long_end,
        as_of=AS_OF,
    )

    secondary_request = evidence.requests[2]
    assert secondary_request == EvidenceRequest.massive_daily_bars(
        ("ABC",),
        date(2024, 1, 8),
        long_end,
    )
    assert result.secondary_coverage_start == date(2024, 1, 8)
    assert result.secondary_coverage_end == long_end
    assert result.secondary_symbol_count == 1
    assert result.reconciliation.status_by_symbol == {"ABC": "passed"}


def test_massive_verification_forwards_symbol_progress_between_stage_boundaries() -> None:
    rows = (
        _row(START, "ABC", open_price=100.0, close=101.0),
        _row(START, "MSFT", open_price=200.0, close=201.0),
    )
    service, _, _, _ = _service(
        rows,
        CorporateActionCoverage(
            matches=(),
            formal_available=True,
            receipt_ids=("a" * 64,),
            receipt_by_provider=(("alpaca_corporate_actions", "a" * 64),),
            received_at=AS_OF,
        ),
    )
    observed: list[tuple[object, ...]] = []

    service.build(
        symbols=("ABC", "MSFT"),
        verification_symbols=("ABC", "MSFT"),
        start=START,
        end=END,
        as_of=AS_OF,
        progress=lambda *event: observed.append(event),
    )

    assert observed == [
        ("alpaca_completed",),
        ("massive_symbol_completed", 1, 2),
        ("massive_symbol_completed", 2, 2),
        ("massive_completed",),
    ]


def test_build_wires_raw_and_split_adjusted_twelve_receipts_into_action_refresh() -> None:
    rows = (
        _row(START, "ABC", open_price=100.0, close=100.0),
        _row(date(2026, 1, 5), "ABC", open_price=100.0, close=100.0),
        _row(END, "ABC", open_price=50.0, close=50.0),
    )
    primary = CorporateActionCandidate.create(
        provider="alpaca_corporate_actions",
        provider_event_id="alpaca-abc-split",
        ticker="ABC",
        action_type="split",
        declaration_date=date(2025, 12, 15),
        effective_date=END,
        record_date=END,
        payable_date=END,
        ratio=Decimal("2"),
        cash=None,
        currency=None,
        received_at=AS_OF,
    )
    record = CorporateActionRecord.from_candidate(primary, receipt_id="a" * 64)
    bootstrap_repository, bootstrap_store = _bootstrap(rows)
    raw_receipt = bootstrap_repository.receipts[("ABC", "none")]
    adjusted_frame = bootstrap_store.frames[raw_receipt.id].copy()
    adjusted_frame.loc[adjusted_frame["session"].lt(END), ["open", "high", "low", "close"]] /= 2
    split_task = BootstrapTask.create(
        provider="twelve_data_bars",
        dataset="us_equity_daily_bars",
        symbol="ABC",
        start=START,
        end=END,
        parameters={"adjust": "splits", "interval": "1day"},
        priority=0,
        credit_cost=1,
        created_at=AS_OF,
    )
    split_receipt = SourceReceipt.create(
        task=split_task,
        received_at=AS_OF,
        available_at=AS_OF,
        raw_sha256=canonical_checksum({"symbol": "ABC", "kind": "splits"}),
        normalized_sha256=canonical_checksum(normalized_frame_records(adjusted_frame)),
        parser_version="twelve-daily-v1",
        license_ref="d" * 64,
        row_count=len(adjusted_frame),
    )
    bootstrap_repository.receipts[("ABC", "splits")] = split_receipt
    bootstrap_store.frames[split_receipt.id] = adjusted_frame

    class SplitActions(Actions):
        def refresh(self, *, symbols, start, end, split_check_builder=None):  # type: ignore[no-untyped-def]
            assert callable(split_check_builder)
            checks = split_check_builder((primary,), AS_OF)
            assert len(checks) == 1
            return CorporateActionCoverage(
                matches=(
                    CorporateActionMatch.from_primary(
                        status="confirmed",
                        record=record,
                        supporting_checksums=(checks[0].checksum,),
                    ),
                ),
                formal_available=True,
                records=(record,),
                receipt_ids=("a" * 64,),
                receipt_by_provider=(("alpaca_corporate_actions", "a" * 64),),
                received_at=AS_OF,
            )

    resolver = Resolver()
    evidence = Evidence(rows)
    actions = SplitActions(CorporateActionCoverage((), False))
    service = AuthoritativeMarketDataService(
        usage_authority=resolver,
        market_evidence=evidence,
        corporate_actions=actions,
        bootstrap_repository=bootstrap_repository,
        bootstrap_evidence_store=bootstrap_store,
        massive_provider=object(),
        reconciler=MarketEvidenceReconciler(),
        clock=lambda: AS_OF,
    )

    result = service.build(symbols=("ABC",), start=START, end=END, as_of=AS_OF)

    assert result.exclusions == ()
    assert result.bars["ticker"].unique().tolist() == ["ABC"]


def test_missing_historical_split_receipt_is_enqueued_and_only_that_symbol_isolated() -> None:
    rows = (
        _row(START, "ABC", open_price=100.0, close=100.0),
        _row(END, "ABC", open_price=50.0, close=50.0),
        _row(START, "MSFT", open_price=200.0, close=200.0),
        _row(END, "MSFT", open_price=201.0, close=201.0),
    )
    primary = CorporateActionCandidate.create(
        provider="alpaca_corporate_actions",
        provider_event_id="alpaca-abc-split-missing-secondary",
        ticker="ABC",
        action_type="split",
        declaration_date=date(2025, 12, 15),
        effective_date=END,
        record_date=END,
        payable_date=END,
        ratio=Decimal("2"),
        cash=None,
        currency=None,
        received_at=AS_OF,
    )
    record = CorporateActionRecord.from_candidate(primary, receipt_id="a" * 64)

    class SplitActions(Actions):
        def refresh(self, *, symbols, start, end, split_check_builder=None):  # type: ignore[no-untyped-def]
            assert callable(split_check_builder)
            assert split_check_builder((primary,), AS_OF) == ()
            return CorporateActionCoverage(
                matches=(CorporateActionMatch.create("single_source", (record,)),),
                formal_available=False,
                records=(record,),
                receipt_ids=("a" * 64,),
                receipt_by_provider=(("alpaca_corporate_actions", "a" * 64),),
                received_at=AS_OF,
            )

    class Bootstrap:
        def __init__(self) -> None:
            self.calls: list[dict[str, object]] = []

        def enqueue_scope(self, *_args, **kwargs):  # type: ignore[no-untyped-def]
            self.calls.append(kwargs)
            return ()

    resolver = Resolver()
    evidence = Evidence(rows)
    actions = SplitActions(CorporateActionCoverage((), False))
    repository, store = _bootstrap(rows)
    bootstrap = Bootstrap()
    service = AuthoritativeMarketDataService(
        usage_authority=resolver,
        market_evidence=evidence,
        corporate_actions=actions,
        bootstrap_repository=repository,
        bootstrap_evidence_store=store,
        data_bootstrap=bootstrap,
        massive_provider=object(),
        reconciler=MarketEvidenceReconciler(),
        clock=lambda: AS_OF,
    )

    result = service.build(symbols=("ABC", "MSFT"), start=START, end=END, as_of=AS_OF)

    assert result.bars["ticker"].unique().tolist() == ["ABC", "MSFT"]
    assert result.exclusions == ()
    assert result.corporate_action_warnings == (("ABC", "corporate_action_unconfirmed"),)
    assert bootstrap.calls == [{"split_candidates": ("ABC",)}]


def test_conflicting_split_adjustment_is_left_unconfirmed_instead_of_blocking_dataset() -> None:
    rows = (
        _row(START, "ABC", open_price=100.0, close=100.0),
        _row(END, "ABC", open_price=50.0, close=50.0),
    )
    candidate = CorporateActionCandidate.create(
        provider="alpaca_corporate_actions",
        provider_event_id="alpaca-abc-conflicting-split",
        ticker="ABC",
        action_type="split",
        declaration_date=date(2025, 12, 15),
        effective_date=END,
        record_date=END,
        payable_date=END,
        ratio=Decimal("2"),
        cash=None,
        currency=None,
        received_at=AS_OF,
    )
    service, _, _, _ = _service(
        rows,
        CorporateActionCoverage((), True, receipt_ids=("a" * 64,)),
    )
    raw_receipt = service.bootstrap_repository.receipts[("ABC", "none")]
    raw_frame = service.bootstrap_evidence_store.frames[raw_receipt.id].copy()
    split_task = BootstrapTask.create(
        provider="twelve_data_bars",
        dataset="us_equity_daily_bars",
        symbol="ABC",
        start=START,
        end=END,
        parameters={"adjust": "splits", "interval": "1day"},
        priority=0,
        credit_cost=1,
        created_at=AS_OF,
    )
    split_receipt = SourceReceipt.create(
        task=split_task,
        received_at=AS_OF,
        available_at=AS_OF,
        raw_sha256=canonical_checksum({"kind": "unchanged-splits"}),
        normalized_sha256=canonical_checksum(normalized_frame_records(raw_frame)),
        parser_version="twelve-daily-v1",
        license_ref="d" * 64,
        row_count=len(raw_frame),
    )
    service.bootstrap_repository.receipts[("ABC", "splits")] = split_receipt
    service.bootstrap_evidence_store.frames[split_receipt.id] = raw_frame

    result = service._split_adjustment_checks((candidate,), start=START, end=END, observed_at=AS_OF)

    assert result == ()


def test_unconfirmed_corporate_action_does_not_discard_official_adjusted_prices() -> None:
    rows = (
        _row(START, "ABC", open_price=100.0, close=100.0),
        _row(START, "MSFT", open_price=200.0, close=200.0),
    )
    single = _records(action_type="split")[0]
    service, _, _, _ = _service(
        rows,
        CorporateActionCoverage(
            matches=(CorporateActionMatch.create("single_source", (single,)),),
            formal_available=False,
            records=(single,),
            receipt_ids=("a" * 64,),
        ),
    )

    result = service.build(
        symbols=("ABC", "MSFT"),
        start=START,
        end=END,
        as_of=AS_OF,
    )

    assert result.bars["ticker"].unique().tolist() == ["ABC", "MSFT"]
    assert result.exclusions == ()
    assert result.corporate_action_warnings == (("ABC", "corporate_action_unconfirmed"),)


def test_missing_adjusted_view_blocks_only_the_affected_symbol() -> None:
    rows = (
        _row(START, "ABC", open_price=100.0, close=100.0),
        _row(START, "MSFT", open_price=200.0, close=200.0),
    )
    service, _, _, _ = _service(
        rows,
        CorporateActionCoverage(matches=(), formal_available=True, receipt_ids=("a" * 64,)),
        adjusted_rows=(rows[1],),
    )

    result = service.build(
        symbols=("ABC", "MSFT"),
        start=START,
        end=END,
        as_of=AS_OF,
    )

    assert result.bars["ticker"].unique().tolist() == ["MSFT"]
    assert result.exclusions == (("ABC", "primary_adjusted_market_data_missing"),)


def test_inconsistent_adjusted_ohlc_factor_blocks_only_the_affected_symbol() -> None:
    raw = (
        _row(START, "ABC", open_price=100.0, close=100.0),
        _row(START, "MSFT", open_price=200.0, close=200.0),
    )
    inconsistent = MarketEvidenceRow.daily_bar(
        session=START,
        ticker="ABC",
        open=90.0,
        high=raw[0].high,
        low=raw[0].low * 0.9,
        close=90.0,
        volume=raw[0].volume,
        trade_count=raw[0].trade_count,
        vwap=raw[0].vwap * 0.9,
        available_at=raw[0].available_at,
    )
    service, _, _, _ = _service(
        raw,
        CorporateActionCoverage(matches=(), formal_available=True, receipt_ids=("a" * 64,)),
        adjusted_rows=(inconsistent, raw[1]),
    )

    result = service.build(
        symbols=("ABC", "MSFT"),
        start=START,
        end=END,
        as_of=AS_OF,
    )

    assert result.bars["ticker"].unique().tolist() == ["MSFT"]
    assert result.exclusions == (("ABC", "primary_adjustment_inconsistent"),)


def test_corporate_action_provider_failure_preserves_exact_source() -> None:
    row = _row(START, "ABC", open_price=100.0, close=100.0)
    service, _, _, _ = _service(
        (row,),
        CorporateActionCoverage(
            matches=(),
            formal_available=False,
            provider_failures=(
                CorporateActionProviderFailure(
                    "alpaca_corporate_actions",
                    "evidence_invalid_response",
                    False,
                ),
            ),
        ),
    )

    with pytest.raises(EvidenceProviderError) as captured:
        service.build(symbols=("ABC",), start=START, end=END, as_of=AS_OF)

    assert captured.value.code == "evidence_invalid_response"
    assert captured.value.provider == "alpaca_corporate_actions"
    assert captured.value.dataset == "us_equity_corporate_actions"


def test_future_available_bar_and_duplicate_pair_fail_closed() -> None:
    future = MarketEvidenceRow.daily_bar(
        session=START,
        ticker="ABC",
        open=100.0,
        high=101.0,
        low=99.0,
        close=100.0,
        volume=1_000_000,
        trade_count=10_000,
        vwap=100.0,
        available_at=datetime(2026, 1, 7, 12, 0, 1, tzinfo=UTC),
    )
    no_actions = CorporateActionCoverage(
        matches=(),
        formal_available=True,
        receipt_ids=("a" * 64,),
    )

    with pytest.raises(ValueError, match="available after"):
        _service((future,), no_actions)[0].build(
            symbols=("ABC",), start=START, end=END, as_of=AS_OF
        )
    row = _row(START, "ABC", open_price=100.0, close=100.0)
    with pytest.raises(ValueError, match="duplicate"):
        _service((row, row), no_actions)[0].build(
            symbols=("ABC",), start=START, end=END, as_of=AS_OF
        )


def test_bar_captured_during_refresh_is_valid_at_the_completed_evidence_time() -> None:
    captured = MarketEvidenceRow.daily_bar(
        session=START,
        ticker="ABC",
        open=100.0,
        high=101.0,
        low=99.0,
        close=100.0,
        volume=1_000_000,
        trade_count=10_000,
        vwap=100.0,
        available_at=AS_OF + timedelta(seconds=1),
    )
    no_actions = CorporateActionCoverage(
        matches=(),
        formal_available=True,
        receipt_ids=("a" * 64,),
    )

    result = _service(
        (captured,),
        no_actions,
        clock=lambda: AS_OF + timedelta(seconds=2),
    )[0].build(symbols=("ABC",), start=START, end=END, as_of=AS_OF)

    assert result.primary_latest_available_at == AS_OF + timedelta(seconds=1)


def test_slow_secondary_capture_is_valid_at_its_actual_completion_time() -> None:
    row = _row(START, "ABC", open_price=100.0, close=100.0)
    no_actions = CorporateActionCoverage(
        matches=(),
        formal_available=True,
        receipt_ids=("a" * 64,),
    )
    completed_times = iter((AS_OF + timedelta(minutes=1), AS_OF + timedelta(minutes=11)))

    result = _service(
        (row,),
        no_actions,
        secondary_received_at=AS_OF + timedelta(minutes=10),
        clock=lambda: next(completed_times),
    )[0].build(symbols=("ABC",), start=START, end=END, as_of=AS_OF)

    assert result.secondary_received_at == AS_OF + timedelta(minutes=10)
    assert result.evidence_as_of == AS_OF + timedelta(minutes=10)


def test_secondary_conflict_blocks_only_affected_symbol() -> None:
    primary = (
        _row(START, "ABC", open_price=100.0, close=100.0),
        _row(START, "MSFT", open_price=200.0, close=200.0),
    )
    secondary = (
        _row(START, "ABC", open_price=102.0, close=102.0),
        _row(START, "MSFT", open_price=200.0, close=200.0),
    )
    no_actions = CorporateActionCoverage(
        matches=(),
        formal_available=True,
        receipt_ids=("a" * 64,),
    )

    result = _service(primary, no_actions, secondary_rows=secondary)[0].build(
        symbols=("ABC", "MSFT"),
        start=START,
        end=END,
        as_of=AS_OF,
    )

    assert result.bars["ticker"].tolist() == ["MSFT"]
    assert result.exclusions == (("ABC", "evidence_mismatch"),)
    assert result.reconciliation.status_by_symbol == {
        "ABC": "evidence_mismatch",
        "MSFT": "passed",
    }


def test_missing_massive_verification_configuration_has_an_exact_blocking_state() -> None:
    row = _row(START, "ABC", open_price=100.0, close=100.0)
    service, _, _, _ = _service(
        (row,),
        CorporateActionCoverage((), True, receipt_ids=("a" * 64,)),
    )
    service.massive_provider = None

    with pytest.raises(ProviderError) as captured:
        service.build(symbols=("ABC",), start=START, end=END, as_of=AS_OF)

    assert captured.value.category == "configuration"
    assert captured.value.provider == "massive_bars"
    assert captured.value.retryable is False


def test_empty_massive_verification_has_an_exact_data_incomplete_state() -> None:
    row = _row(START, "ABC", open_price=100.0, close=100.0)
    service = _service(
        (row,),
        CorporateActionCoverage((), True, receipt_ids=("a" * 64,)),
        secondary_rows=(),
    )[0]

    with pytest.raises(ProviderError) as captured:
        service.build(symbols=("ABC",), start=START, end=END, as_of=AS_OF)

    assert captured.value.category == "point_in_time_incomplete"
    assert captured.value.provider == "massive_bars"
    assert captured.value.dataset == "us_equity_daily_bars"
    assert captured.value.retryable is True


def test_cboe_index_history_has_its_own_dataset_authority_and_receipt() -> None:
    index_row = MarketEvidenceRow.daily_bar(
        session=START,
        ticker="I:VIX",
        open=15.0,
        high=16.0,
        low=14.0,
        close=15.5,
        volume=0.0,
        trade_count=0,
        vwap=15.5,
        available_at=AS_OF,
    )
    service, resolver, evidence, _actions = _service(
        (index_row,),
        CorporateActionCoverage((), True),
    )
    evidence.rows[("cboe_indices", "raw")] = (index_row,)

    result = service.build_index(
        symbol="I:VIX",
        start=START,
        end=END,
        as_of=AS_OF,
    )

    assert result.frame[["session", "series", "value"]].to_dict("records") == [
        {"session": START, "series": "VIX", "value": 15.5}
    ]
    assert result.receipt_id in evidence.receipt_rows
    assert resolver.calls[-2:] == [
        ("cboe_indices", "live_decision"),
        ("cboe_indices", "raw_storage"),
    ]
    assert resolver.datasets[-2:] == ["us_index_daily_bars", "us_index_daily_bars"]
