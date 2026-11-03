from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from us_stock_quant.domain.market_evidence import (
    CorporateActionMatch,
    CorporateActionRecord,
    CorporateActionSupport,
    EvidenceReceipt,
    EvidenceRequest,
    MarketEvidenceRow,
    SplitAdjustmentCheck,
)

START = date(2024, 1, 2)
END = date(2024, 1, 5)
RECEIVED_AT = datetime(2024, 1, 6, 12, tzinfo=UTC)


def test_sip_request_requires_exact_formal_policy_and_canonical_symbols() -> None:
    request = EvidenceRequest.sip_daily_bars(
        symbols=("SPY", "aapl", "SPY"),
        start=START,
        end=END,
    )

    assert request.provider == "alpaca_sip"
    assert request.kind == "daily_bars"
    assert request.feed == "sip"
    assert request.adjustment == "raw"
    assert request.timeframe == "1Day"
    assert request.symbols == ("AAPL", "SPY")
    assert len(request.checksum) == 64
    assert request == EvidenceRequest.sip_daily_bars(symbols=("AAPL", "SPY"), start=START, end=END)


def test_sip_request_can_bind_an_independent_all_adjusted_view() -> None:
    raw = EvidenceRequest.sip_daily_bars(("AAPL",), START, END)
    adjusted = EvidenceRequest.sip_daily_bars(
        ("AAPL",),
        START,
        END,
        adjustment="all",
    )

    assert adjusted.adjustment == "all"
    assert adjusted.checksum != raw.checksum


def test_sip_request_rejects_a_non_formal_adjustment_mode() -> None:
    with pytest.raises(ValueError, match="market evidence request is invalid"):
        EvidenceRequest.sip_daily_bars(
            ("AAPL",),
            START,
            END,
            adjustment="dividend",  # type: ignore[arg-type]
        )


def test_massive_index_request_preserves_the_official_index_identity() -> None:
    request = EvidenceRequest.massive_daily_bars(("I:VIX",), START, END)

    assert request.symbols == ("I:VIX",)
    row = MarketEvidenceRow.daily_bar(
        session=START,
        ticker="I:VIX",
        open=15.0,
        high=16.0,
        low=14.0,
        close=15.5,
        volume=0.0,
        trade_count=0,
        vwap=15.5,
        available_at=RECEIVED_AT,
    )
    assert row.ticker == "I:VIX"


@pytest.mark.parametrize(
    ("symbols", "start", "end"),
    [
        ((), START, END),
        (("",), START, END),
        (("AAPL?query=x",), START, END),
        (("AAPL",), END, START),
    ],
)
def test_sip_request_rejects_invalid_public_scope(
    symbols: tuple[str, ...], start: date, end: date
) -> None:
    with pytest.raises(ValueError, match="market evidence request is invalid"):
        EvidenceRequest.sip_daily_bars(symbols=symbols, start=start, end=end)


def test_daily_bar_is_strict_and_content_addressed() -> None:
    row = MarketEvidenceRow.daily_bar(
        session=START,
        ticker="aapl",
        open=185.0,
        high=188.0,
        low=184.0,
        close=187.0,
        volume=1_000_000.0,
        trade_count=50_000,
        vwap=186.5,
        available_at=RECEIVED_AT,
    )

    assert row.ticker == "AAPL"
    assert row.session == START
    assert row.vwap == 186.5
    assert len(row.checksum) == 64


@pytest.mark.parametrize("value", [float("nan"), float("inf"), True, "185.0"])
def test_daily_bar_rejects_non_exact_numbers(value: object) -> None:
    with pytest.raises(ValueError, match="market evidence row is invalid"):
        MarketEvidenceRow.daily_bar(
            session=START,
            ticker="AAPL",
            open=value,
            high=188.0,
            low=184.0,
            close=187.0,
            volume=1_000_000.0,
            trade_count=50_000,
            vwap=186.5,
            available_at=RECEIVED_AT,
        )


def test_receipt_binds_request_pages_and_rows() -> None:
    request = EvidenceRequest.sip_daily_bars(("AAPL",), START, END)
    row = MarketEvidenceRow.daily_bar(
        session=START,
        ticker="AAPL",
        open=185.0,
        high=188.0,
        low=184.0,
        close=187.0,
        volume=1_000_000.0,
        trade_count=50_000,
        vwap=186.5,
        available_at=RECEIVED_AT,
    )
    receipt = EvidenceReceipt.create(
        request=request,
        page_checksums=("a" * 64, "b" * 64),
        rows=(row,),
        received_at=RECEIVED_AT,
        parser_version="alpaca-sip-bars-v1",
    )

    assert receipt.request_checksum == request.checksum
    assert receipt.row_checksums == (row.checksum,)
    assert receipt.page_checksums == ("a" * 64, "b" * 64)
    assert len(receipt.id) == 64
    assert len(receipt.content_checksum) == 64


def test_corporate_action_match_uses_exact_decimal_economics() -> None:
    received_at = datetime(2024, 6, 11, 12, tzinfo=UTC)
    alpaca = CorporateActionRecord.split(
        provider="alpaca_corporate_actions",
        provider_event_id="alpaca-1",
        ticker="NVDA",
        declaration_date=date(2024, 5, 22),
        effective_date=date(2024, 6, 10),
        record_date=date(2024, 6, 7),
        payable_date=date(2024, 6, 7),
        ratio=Decimal("10"),
        received_at=received_at,
        receipt_id="a" * 64,
    )
    massive = CorporateActionRecord.split(
        provider="massive_corporate_actions",
        provider_event_id="massive-1",
        ticker="NVDA",
        declaration_date=date(2024, 5, 22),
        effective_date=date(2024, 6, 10),
        record_date=date(2024, 6, 7),
        payable_date=date(2024, 6, 7),
        ratio=Decimal("10"),
        received_at=received_at,
        receipt_id="b" * 64,
    )

    match = CorporateActionMatch.confirmed(alpaca, massive)

    assert match.status == "confirmed"
    assert match.ticker == "NVDA"
    assert match.ratio == Decimal("10")
    assert match.source_event_checksums == tuple(sorted((alpaca.checksum, massive.checksum)))


def test_corporate_action_record_rejects_a_declaration_after_receipt() -> None:
    with pytest.raises(ValueError, match="corporate action is invalid"):
        CorporateActionRecord.split(
            provider="alpaca_corporate_actions",
            provider_event_id="future-declaration",
            ticker="NVDA",
            declaration_date=date(2024, 5, 22),
            effective_date=date(2024, 6, 10),
            record_date=date(2024, 6, 7),
            payable_date=date(2024, 6, 7),
            ratio=Decimal("10"),
            received_at=RECEIVED_AT,
            receipt_id="a" * 64,
        )


def test_confirmed_match_rejects_different_economics() -> None:
    first = CorporateActionRecord.dividend(
        provider="alpaca_corporate_actions",
        provider_event_id="a",
        ticker="AAPL",
        declaration_date=date(2024, 1, 1),
        effective_date=date(2024, 2, 1),
        record_date=date(2024, 2, 2),
        payable_date=date(2024, 2, 8),
        cash=Decimal("0.25"),
        currency="USD",
        received_at=RECEIVED_AT,
        receipt_id="a" * 64,
    )
    second = CorporateActionRecord.dividend(
        provider="massive_corporate_actions",
        provider_event_id="b",
        ticker="AAPL",
        declaration_date=date(2024, 1, 1),
        effective_date=date(2024, 2, 1),
        record_date=date(2024, 2, 2),
        payable_date=date(2024, 2, 8),
        cash=Decimal("0.26"),
        currency="USD",
        received_at=RECEIVED_AT,
        receipt_id="b" * 64,
    )

    with pytest.raises(ValueError, match="corporate action match is invalid"):
        CorporateActionMatch.confirmed(first, second)


def test_cross_provider_dividend_confirmation_uses_secondary_usd_economics() -> None:
    alpaca = CorporateActionRecord.dividend(
        provider="alpaca_corporate_actions",
        provider_event_id="alpaca-acn-dividend",
        ticker="ACN",
        declaration_date=date(2024, 1, 2),
        effective_date=date(2024, 2, 1),
        record_date=date(2024, 2, 2),
        payable_date=date(2024, 2, 8),
        cash=Decimal("1.29"),
        currency=None,
        received_at=RECEIVED_AT,
        receipt_id="a" * 64,
    )
    massive = CorporateActionRecord.dividend(
        provider="massive_corporate_actions",
        provider_event_id="massive-acn-dividend",
        ticker="ACN",
        declaration_date=None,
        effective_date=date(2024, 2, 1),
        record_date=date(2024, 2, 2),
        payable_date=date(2024, 2, 9),
        cash=Decimal("1.29"),
        currency="USD",
        received_at=RECEIVED_AT,
        receipt_id="b" * 64,
    )

    match = CorporateActionMatch.confirmed_dividend(alpaca, massive)

    assert match.status == "confirmed"
    assert match.cash == Decimal("1.29")
    assert match.currency == "USD"
    assert match.source_event_checksums == tuple(sorted((alpaca.checksum, massive.checksum)))


def test_cross_provider_dividend_confirmation_rejects_cash_mismatch() -> None:
    common = {
        "ticker": "ACN",
        "declaration_date": date(2024, 1, 2),
        "effective_date": date(2024, 2, 1),
        "record_date": date(2024, 2, 2),
        "payable_date": date(2024, 2, 8),
        "received_at": RECEIVED_AT,
    }
    alpaca = CorporateActionRecord.dividend(
        provider="alpaca_corporate_actions",
        provider_event_id="alpaca-acn-dividend",
        cash=Decimal("1.29"),
        currency=None,
        receipt_id="a" * 64,
        **common,
    )
    massive = CorporateActionRecord.dividend(
        provider="massive_corporate_actions",
        provider_event_id="massive-acn-dividend",
        cash=Decimal("1.30"),
        currency="USD",
        receipt_id="b" * 64,
        **common,
    )

    with pytest.raises(ValueError, match="corporate action match is invalid"):
        CorporateActionMatch.confirmed_dividend(alpaca, massive)


def test_dividend_record_preserves_unknown_record_and_payable_dates() -> None:
    record = CorporateActionRecord.dividend(
        provider="alpaca_corporate_actions",
        provider_event_id="dividend-without-settlement-dates",
        ticker="AAPL",
        declaration_date=date(2024, 1, 1),
        effective_date=date(2024, 2, 1),
        record_date=None,
        payable_date=None,
        cash=Decimal("0.25"),
        currency="USD",
        received_at=RECEIVED_AT,
        receipt_id="a" * 64,
    )

    assert record.record_date is None
    assert record.payable_date is None


def test_split_adjustment_check_binds_both_twelve_receipts() -> None:
    check = SplitAdjustmentCheck.create(
        ticker="intc",
        effective_date=date(2026, 8, 1),
        ratio=Decimal("2"),
        raw_receipt_id="b" * 64,
        adjusted_receipt_id="c" * 64,
        observed_at=RECEIVED_AT,
    )

    assert check.ticker == "INTC"
    assert check.ratio == Decimal("2")
    assert len(check.checksum) == 64


def test_corporate_action_support_does_not_require_an_invented_effective_date() -> None:
    support = CorporateActionSupport.create(
        provider="sec_edgar",
        ticker="INTC",
        action_type="dividend",
        effective_date=None,
        evidence_id="d" * 64,
        available_at=RECEIVED_AT,
    )

    assert support.effective_date is None
    assert len(support.checksum) == 64
