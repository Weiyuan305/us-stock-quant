from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from us_stock_quant.application.authoritative_market_data import (
    AuthoritativeMarketDataService,
)
from us_stock_quant.application.corporate_action_evidence import CorporateActionCoverage
from us_stock_quant.domain.data_authority import DataUsageGrant
from us_stock_quant.domain.market_evidence import (
    CorporateActionMatch,
    CorporateActionRecord,
    EvidenceReceipt,
    EvidenceRequest,
    MarketEvidenceRow,
)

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
        self.purposes: list[str] = []

    def resolve(self, *, provider, dataset, purpose, now):  # type: ignore[no-untyped-def]
        assert provider == "alpaca_sip"
        assert dataset == "us_equity_daily_bars"
        assert now == AS_OF
        self.purposes.append(purpose)
        return DataUsageGrant.create(
            provider=provider,
            dataset=dataset,
            license_attestation_id="c" * 64,
            permissions=("live_decision", "raw_storage", "derived_storage"),
            expires_at=datetime(2027, 1, 7, tzinfo=UTC),
        )


class Evidence:
    def __init__(self, rows: tuple[MarketEvidenceRow, ...]) -> None:
        self.rows = rows
        self.request: EvidenceRequest | None = None

    def capture(self, request: EvidenceRequest) -> EvidenceReceipt:
        self.request = request
        return EvidenceReceipt.create(
            request=request,
            page_checksums=("d" * 64,),
            rows=self.rows,
            received_at=AS_OF,
            parser_version="fixture-v1",
        )

    def daily_bars(self, _receipt_id: str) -> tuple[MarketEvidenceRow, ...]:
        return self.rows


class Actions:
    def __init__(self, coverage: CorporateActionCoverage) -> None:
        self.coverage = coverage
        self.scope = None

    def refresh(self, *, symbols, start, end):  # type: ignore[no-untyped-def]
        self.scope = (symbols, start, end)
        return self.coverage


def _service(
    rows: tuple[MarketEvidenceRow, ...],
    coverage: CorporateActionCoverage,
) -> tuple[AuthoritativeMarketDataService, Resolver, Evidence, Actions]:
    resolver = Resolver()
    evidence = Evidence(rows)
    actions = Actions(coverage)
    return (
        AuthoritativeMarketDataService(
            usage_authority=resolver,
            market_evidence=evidence,
            corporate_actions=actions,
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
    split = _records(action_type="split")
    dividend = _records(action_type="dividend")
    matches = (
        CorporateActionMatch.confirmed(*split),
        CorporateActionMatch.confirmed(*dividend),
    )
    service, resolver, evidence, actions = _service(
        rows,
        CorporateActionCoverage(
            matches=matches,
            formal_available=True,
            records=(*split, *dividend),
            receipt_ids=("a" * 64, "b" * 64),
        ),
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
    assert result.exclusions == ()
    assert resolver.purposes == ["live_decision", "raw_storage", "derived_storage"]
    assert evidence.request == EvidenceRequest.sip_daily_bars(("ABC",), START, END)
    assert actions.scope == (("ABC",), START, END)
    assert result.bars["row_checksum"].str.fullmatch(r"[0-9a-f]{64}").all()


def test_unconfirmed_corporate_action_blocks_only_affected_symbol() -> None:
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
            receipt_ids=("a" * 64, "b" * 64),
        ),
    )

    result = service.build(
        symbols=("ABC", "MSFT"),
        start=START,
        end=END,
        as_of=AS_OF,
    )

    assert result.bars["ticker"].unique().tolist() == ["MSFT"]
    assert result.exclusions == (("ABC", "corporate_action_unconfirmed"),)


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
        receipt_ids=("a" * 64, "b" * 64),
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
