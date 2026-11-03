from __future__ import annotations

from datetime import UTC, date, datetime

import pandas as pd
import pytest

from us_stock_quant.application.sec_financial_factor_v2 import (
    SEC_FINANCIAL_V2_COLUMNS,
    materialize_sec_financial_v2,
)
from us_stock_quant.infrastructure.sec_filing_shares_v2 import (
    FilingShareFact,
    FilingSharesEvidence,
)

_ACCEPTED = datetime(2025, 2, 1, 19, tzinfo=UTC)


def _fact(tag: str, value: float, *, unit: str = "USD") -> dict[str, object]:
    return {
        "ticker": "BANK",
        "cik": 101,
        "tag": tag,
        "value": value,
        "unit": unit,
        "period_start": date(2024, 1, 1),
        "period_end": date(2024, 12, 31),
        "fiscal_year": 2024,
        "fiscal_period": "FY",
        "form": "10-K",
        "filing_date": _ACCEPTED.date(),
        "accepted_at": _ACCEPTED,
        "available_at": _ACCEPTED,
        "accession": "0000000101-25-000001",
    }


def _facts() -> pd.DataFrame:
    flows = []
    for fiscal_period, period_end, value, form in (
        ("Q1", date(2024, 3, 31), 10, "10-Q"),
        ("Q2", date(2024, 6, 30), 30, "10-Q"),
        ("Q3", date(2024, 9, 30), 60, "10-Q"),
        ("FY", date(2024, 12, 31), 100, "10-K"),
    ):
        row = _fact("NetIncomeLoss", value)
        row.update(fiscal_period=fiscal_period, period_end=period_end, form=form)
        flows.append(row)
    opening_equity = _fact("StockholdersEquity", 800)
    opening_equity.update(
        period_start=date(2023, 12, 31),
        period_end=date(2023, 12, 31),
        fiscal_year=2023,
    )
    return pd.DataFrame(
        [*flows, opening_equity, _fact("StockholdersEquity", 1000), _fact("Assets", 10000)]
    )


def _shares(*, multiclass: bool = False) -> FilingSharesEvidence:
    facts = [
        FilingShareFact(
            date(2024, 12, 31),
            "test:ClassAMember" if multiclass else None,
            10,
            "EntityCommonStockSharesOutstanding",
            "a",
        )
    ]
    if multiclass:
        facts.append(
            FilingShareFact(
                date(2024, 12, 31),
                "test:ClassBMember",
                5,
                "EntityCommonStockSharesOutstanding",
                "b",
            )
        )
    return FilingSharesEvidence(
        cik=101,
        accession="0000000101-25-000001",
        accepted_at=_ACCEPTED,
        received_at=datetime(2026, 10, 8, 7, tzinfo=UTC),
        source_url="https://www.sec.gov/Archives/edgar/data/101/000000010125000001/a_htm.xml",
        source_sha256="a" * 64,
        facts=tuple(facts),
    )


def _features(*, sector: str = "Financials", decision_at: datetime | None = None) -> pd.DataFrame:
    instant = decision_at or datetime(2025, 2, 3, 21, tzinfo=UTC)
    return pd.DataFrame(
        [
            {
                "session": instant.date(),
                "ticker": "BANK",
                "cik": 101,
                "sector": sector,
                "decision_at": instant,
                "close": 50.0,
            }
        ]
    )


def test_financial_v2_uses_profitability_capital_ratio_and_safe_book_yield() -> None:
    facts = _facts()
    result = materialize_sec_financial_v2(_features(), facts, (_shares(),))
    assert result.loc[0, "sec_financial_roe_v2"] == pytest.approx(100 / 900)
    assert result.loc[0, "sec_financial_equity_assets_v2"] == pytest.approx(0.1)
    assert result.loc[0, "sec_financial_book_yield_v2"] == pytest.approx(2.0)
    assert result.loc[0, "sec_financial_book_yield_v2_available_at"] == _ACCEPTED
    assert "0000000101-25-000001" in result.loc[0, "sec_financial_book_yield_v2_evidence"]
    assert not any("debt" in name or "fcf" in name for name in SEC_FINANCIAL_V2_COLUMNS)


def test_financial_v2_blocks_multiclass_valuation_but_keeps_roe() -> None:
    facts = _facts()
    result = materialize_sec_financial_v2(_features(), facts, (_shares(multiclass=True),))
    assert result.loc[0, "sec_financial_roe_v2"] == pytest.approx(100 / 900)
    assert pd.isna(result.loc[0, "sec_financial_book_yield_v2"])
    assert result.loc[0, "sec_financial_book_yield_v2_block_reason"] == "multiclass_price_unproven"


def test_financial_v2_does_not_score_nonfinancial_or_future_filing() -> None:
    facts = _facts()
    not_financial = materialize_sec_financial_v2(
        _features(sector="Technology"), facts, (_shares(),)
    )
    assert all(pd.isna(not_financial.loc[0, name]) for name in SEC_FINANCIAL_V2_COLUMNS)
    early = materialize_sec_financial_v2(
        _features(decision_at=datetime(2025, 1, 31, 21, tzinfo=UTC)), facts, (_shares(),)
    )
    assert all(pd.isna(early.loc[0, name]) for name in SEC_FINANCIAL_V2_COLUMNS)


def test_financial_v2_blocks_issuer_valuation_when_two_traded_classes_share_cik() -> None:
    features = _features()
    second = features.copy()
    second["ticker"] = "BANK.B"
    result = materialize_sec_financial_v2(
        pd.concat([features, second], ignore_index=True), _facts(), (_shares(),)
    )
    assert result["sec_financial_book_yield_v2"].isna().all()
    assert set(result["sec_financial_book_yield_v2_block_reason"]) == {"multiple_traded_classes"}


def test_financial_v2_does_not_call_trailing_profit_over_ending_equity_roe() -> None:
    facts = _facts()
    facts = facts.loc[
        ~(facts["tag"].eq("StockholdersEquity") & facts["period_end"].eq(date(2023, 12, 31)))
    ]
    result = materialize_sec_financial_v2(_features(), facts, (_shares(),))
    assert pd.isna(result.loc[0, "sec_financial_roe_v2"])
    assert result.loc[0, "sec_financial_roe_v2_block_reason"] == "missing_opening_equity"


def test_financial_v2_never_divides_equity_by_assets_from_different_periods() -> None:
    facts = _facts()
    facts.loc[facts["tag"].eq("Assets"), "period_end"] = date(2024, 9, 30)

    result = materialize_sec_financial_v2(_features(), facts, (_shares(),))

    assert pd.isna(result.loc[0, "sec_financial_equity_assets_v2"])
    assert result.loc[0, "sec_financial_equity_assets_v2_block_reason"] == (
        "misaligned_equity_assets_period"
    )


def test_financial_v2_blocks_old_share_count_for_current_market_cap() -> None:
    result = materialize_sec_financial_v2(
        _features(decision_at=datetime(2025, 9, 4, 20, tzinfo=UTC)),
        _facts(),
        (_shares(),),
    )

    assert pd.isna(result.loc[0, "sec_financial_book_yield_v2"])
    assert result.loc[0, "sec_financial_book_yield_v2_block_reason"] == (
        "stale_original_filing_shares"
    )
