from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

import pandas as pd
import pytest

import us_stock_quant.application.sec_factor_research as sec_factor_research
from us_stock_quant.application.sec_factor_research import (
    FOUR_FACTOR_RECIPES,
    SecFourFactorCandidateService,
    materialize_sec_four_factors,
    materialize_sec_market_cap,
    sec_factor_required_tags,
)
from us_stock_quant.domain.research_protocol import FactorSource
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import (
    DataSnapshotORM,
    QuantResearchRunORM,
    ResearchContextSnapshotORM,
)


def _fact(
    tag: str,
    value: float,
    *,
    fiscal_period: str,
    period_start: date,
    period_end: date,
    filed_at: datetime,
    accession: str,
    form: str = "10-Q",
    unit: str = "USD",
) -> dict[str, object]:
    return {
        "ticker": "AAPL",
        "tag": tag,
        "value": value,
        "unit": unit,
        "period_start": period_start,
        "period_end": period_end,
        "fiscal_year": 2024,
        "fiscal_period": fiscal_period,
        "form": form,
        "filing_date": filed_at.date(),
        "accepted_at": filed_at,
        "available_at": filed_at,
        "accession": accession,
    }


def _facts(*, amendment_at: datetime | None = None, include_capex: bool = True) -> pd.DataFrame:
    filed = datetime(2024, 11, 1, 19, tzinfo=UTC)
    rows: list[dict[str, object]] = []
    flows = {
        "RevenueFromContractWithCustomerExcludingAssessedTax": (200, 410, 620, 840),
        "NetIncomeLoss": (20, 45, 70, 100),
        "NetCashProvidedByUsedInOperatingActivities": (30, 65, 100, 145),
        "PaymentsToAcquirePropertyPlantAndEquipment": (5, 12, 20, 30),
    }
    for tag, (q1, q2_ytd, q3_ytd, annual) in flows.items():
        if tag == "PaymentsToAcquirePropertyPlantAndEquipment" and not include_capex:
            continue
        rows.extend(
            [
                _fact(
                    tag,
                    q1,
                    fiscal_period="Q1",
                    period_start=date(2024, 1, 1),
                    period_end=date(2024, 3, 31),
                    filed_at=datetime(2024, 5, 1, 19, tzinfo=UTC),
                    accession=f"{tag}-q1",
                ),
                _fact(
                    tag,
                    q2_ytd,
                    fiscal_period="Q2",
                    period_start=date(2024, 1, 1),
                    period_end=date(2024, 6, 30),
                    filed_at=datetime(2024, 8, 1, 19, tzinfo=UTC),
                    accession=f"{tag}-q2-ytd",
                ),
                _fact(
                    tag,
                    q3_ytd,
                    fiscal_period="Q3",
                    period_start=date(2024, 1, 1),
                    period_end=date(2024, 9, 30),
                    filed_at=filed,
                    accession=f"{tag}-q3-ytd",
                ),
                _fact(
                    tag,
                    annual,
                    fiscal_period="FY",
                    period_start=date(2024, 1, 1),
                    period_end=date(2024, 12, 31),
                    filed_at=datetime(2025, 2, 1, 19, tzinfo=UTC),
                    accession=f"{tag}-fy",
                    form="10-K",
                ),
            ]
        )
    if amendment_at is not None:
        rows.append(
            _fact(
                "NetIncomeLoss",
                110,
                fiscal_period="FY",
                period_start=date(2024, 1, 1),
                period_end=date(2024, 12, 31),
                filed_at=amendment_at,
                accession="NetIncomeLoss-fy-amendment",
                form="10-K/A",
            )
        )
    rows.extend(
        [
            _fact(
                "StockholdersEquity",
                400,
                fiscal_period="Q4",
                period_start=date(2024, 12, 31),
                period_end=date(2024, 12, 31),
                filed_at=datetime(2025, 2, 1, 19, tzinfo=UTC),
                accession="equity",
            ),
            _fact(
                "LongTermDebtCurrent",
                20,
                fiscal_period="Q4",
                period_start=date(2024, 12, 31),
                period_end=date(2024, 12, 31),
                filed_at=datetime(2025, 2, 1, 19, tzinfo=UTC),
                accession="debt-current",
            ),
            _fact(
                "LongTermDebtNoncurrent",
                80,
                fiscal_period="Q4",
                period_start=date(2024, 12, 31),
                period_end=date(2024, 12, 31),
                filed_at=datetime(2025, 2, 1, 19, tzinfo=UTC),
                accession="debt-noncurrent",
            ),
            _fact(
                "EntityCommonStockSharesOutstanding",
                10,
                fiscal_period="Q4",
                period_start=date(2024, 12, 31),
                period_end=date(2024, 12, 31),
                filed_at=datetime(2025, 2, 1, 19, tzinfo=UTC),
                accession="shares",
                unit="shares",
            ),
        ]
    )
    return pd.DataFrame(rows)


def _features(decision_at: datetime) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "session": decision_at.date(),
                "ticker": "AAPL",
                "decision_at": decision_at,
                "close": 50.0,
            }
        ]
    )


def _features_with_cik(decision_at: datetime, cik: int, *, close: float = 50.0) -> pd.DataFrame:
    return _features(decision_at).assign(cik=cik, close=close)


def _facts_with_cik(
    cik: int,
    *,
    available_at: datetime | None = None,
    shares: float = 10.0,
) -> pd.DataFrame:
    facts = _facts()
    facts.insert(1, "cik", cik)
    facts.loc[
        facts["tag"].eq("EntityCommonStockSharesOutstanding"),
        "value",
    ] = shares
    if available_at is not None:
        facts["filing_date"] = available_at.date()
        facts["accepted_at"] = available_at
        facts["available_at"] = available_at
    return facts


def _database_with_context(path: Path) -> Database:
    database = Database.from_path(path)
    database.initialize()
    now = datetime(2026, 8, 24, 20, tzinfo=UTC)
    with database.session_factory.begin() as session:
        session.add(
            DataSnapshotORM(
                id="live-sec-snapshot",
                mode="live",
                state="fresh",
                latest_session=date(2026, 8, 24),
                manifest_json={
                    "files": {
                        "sec_facts": {
                            "path": "sec_facts.parquet",
                            "rows": 1,
                            "sha256": "d" * 64,
                        }
                    }
                },
                checksum="e" * 64,
                active=True,
                created_at=now,
            )
        )
        session.add(
            QuantResearchRunORM(
                id="sec-run",
                mode="live",
                question="Prepare fixed SEC candidates.",
                max_rounds=8,
                include_trading_reports=False,
                state="running",
                current_node="formalizing",
                completed_rounds=0,
                context_id="sec-context",
                campaign_id=None,
                stop_reason=None,
                error_json=None,
                report_json=None,
                created_at=now,
                updated_at=now,
            )
        )
        session.add(
            ResearchContextSnapshotORM(
                id="sec-context",
                run_id="sec-run",
                checksum="f" * 64,
                relative_path="authorities/sec-run/context/manifest.json",
                manifest_json={
                    "schema_version": 1,
                    "mode": "live",
                    "run_id": "sec-run",
                    "snapshot_id": "live-sec-snapshot",
                    "snapshot_checksum": "e" * 64,
                },
                created_at=now,
            )
        )
    return database


def test_four_recipes_are_fixed_sec_candidates_without_activation_authority() -> None:
    assert [recipe.name for recipe in FOUR_FACTOR_RECIPES] == [
        "sec-quality-v1",
        "sec-balance-quality-v1",
        "sec-earnings-yield-v1",
        "sec-fcf-yield-v1",
    ]
    assert [recipe.source_dependencies for recipe in FOUR_FACTOR_RECIPES] == [
        (FactorSource.SEC,),
        (FactorSource.SEC,),
        (FactorSource.SEC, FactorSource.PRICE_VOLUME),
        (FactorSource.SEC, FactorSource.PRICE_VOLUME),
    ]
    assert all(recipe.primary_horizon == 20 for recipe in FOUR_FACTOR_RECIPES)


def test_coverage_resolves_the_exact_tags_used_by_each_derived_factor() -> None:
    assert sec_factor_required_tags(_facts(), ("sec_earnings_yield", "sec_fcf_yield")) == (
        "EntityCommonStockSharesOutstanding",
        "NetCashProvidedByUsedInOperatingActivities",
        "NetIncomeLoss",
        "PaymentsToAcquirePropertyPlantAndEquipment",
    )


def test_candidate_tag_subset_keeps_aliases_used_by_different_tickers() -> None:
    facts = _facts()
    alternate = facts.loc[facts["tag"].eq("EntityCommonStockSharesOutstanding")].assign(
        ticker="MSFT", tag="CommonStockSharesOutstanding", accession="msft-shares"
    )
    facts = pd.concat([facts, alternate], ignore_index=True)

    tags = sec_factor_research.sec_factor_candidate_tags(
        facts,
        ("sec_earnings_yield", "sec_fcf_yield"),
    )

    assert "EntityCommonStockSharesOutstanding" in tags
    assert "CommonStockSharesOutstanding" in tags
    assert "StockholdersEquity" not in tags


def test_candidate_prepare_requires_one_bound_live_sec_context(tmp_path: Path) -> None:
    database = _database_with_context(tmp_path / "sec-candidate.sqlite3")
    try:
        service = SecFourFactorCandidateService(database)

        assert service.prepare("sec-context") == FOUR_FACTOR_RECIPES

        with database.session_factory.begin() as session:
            snapshot = session.get(DataSnapshotORM, "live-sec-snapshot")
            assert snapshot is not None
            snapshot.manifest_json = {"files": {}}
        with pytest.raises(ValueError, match="SEC facts"):
            service.prepare("sec-context")
    finally:
        database.engine.dispose()


def test_ttm_uses_four_nonoverlapping_quarters_and_preserves_accessions() -> None:
    result = materialize_sec_four_factors(
        _features(datetime(2025, 2, 3, 21, tzinfo=UTC)),
        _facts(),
        ("sec_quality", "sec_balance_quality", "sec_earnings_yield", "sec_fcf_yield"),
    )

    assert result.loc[0, "sec_quality"] == pytest.approx(
        ((100 / 400) * 0.30 + (100 / 840) * 0.25 + (115 / 840) * 0.25) / 0.80
    )
    assert result.loc[0, "sec_balance_quality"] == pytest.approx(-0.25)
    assert result.loc[0, "sec_earnings_yield"] == pytest.approx(0.2)
    assert result.loc[0, "sec_fcf_yield"] == pytest.approx(0.23)
    evidence = result.loc[0, "sec_quality_evidence"]
    assert "NetIncomeLoss-q1" in evidence
    assert "NetIncomeLoss-q2-ytd" in evidence
    assert "NetIncomeLoss-q3-ytd" in evidence
    assert "NetIncomeLoss-fy" in evidence


def test_legacy_revenue_and_capital_lease_tags_fill_real_factor_inputs() -> None:
    facts = _facts()
    aliases = {
        "RevenueFromContractWithCustomerExcludingAssessedTax": "SalesRevenueNet",
        "LongTermDebtCurrent": "LongTermDebtAndCapitalLeaseObligationsCurrent",
        "LongTermDebtNoncurrent": "LongTermDebtAndCapitalLeaseObligations",
    }
    facts["tag"] = facts["tag"].replace(aliases)
    result = materialize_sec_four_factors(
        _features(datetime(2025, 2, 3, 21, tzinfo=UTC)),
        facts,
        ("sec_quality", "sec_balance_quality"),
    )
    assert result.loc[0, "sec_quality"] == pytest.approx(
        ((100 / 400) * 0.30 + (100 / 840) * 0.25 + (115 / 840) * 0.25) / 0.80
    )
    assert result.loc[0, "sec_balance_quality"] == pytest.approx(-0.25)


def test_flow_aliases_can_switch_across_fiscal_quarters_for_one_issuer() -> None:
    cik = 320_193
    facts = _facts_with_cik(cik)
    switched = facts["tag"].eq("NetIncomeLoss") & facts["fiscal_period"].isin({"Q1", "Q2"})
    facts.loc[switched, "tag"] = "ProfitLoss"
    facts.loc[switched, "accession"] = facts.loc[switched, "accession"].str.replace(
        "NetIncomeLoss",
        "ProfitLoss",
    )

    result = materialize_sec_four_factors(
        _features_with_cik(datetime(2025, 2, 3, 21, tzinfo=UTC), cik),
        facts,
        ("sec_earnings_yield",),
    )

    assert result.loc[0, "sec_earnings_yield"] == pytest.approx(0.2)
    evidence = result.loc[0, "sec_earnings_yield_evidence"]
    assert "ProfitLoss-q1" in evidence
    assert "ProfitLoss-q2-ytd" in evidence
    assert "NetIncomeLoss-q3-ytd" in evidence
    assert "NetIncomeLoss-fy" in evidence


def test_same_quarter_aliases_use_priority_once_without_losing_other_quarters() -> None:
    cik = 320_193
    facts = _facts_with_cik(cik)
    income = facts.loc[facts["tag"].eq("NetIncomeLoss")].copy()
    facts.loc[facts["tag"].eq("NetIncomeLoss"), "tag"] = "ProfitLoss"
    facts.loc[facts["tag"].eq("ProfitLoss"), "accession"] = facts.loc[
        facts["tag"].eq("ProfitLoss"), "accession"
    ].str.replace("NetIncomeLoss", "ProfitLoss")
    preferred_q2 = income.loc[income["fiscal_period"].eq("Q2")].copy()
    preferred_q2["value"] = 50.0
    preferred_q2["accession"] = "NetIncomeLoss-q2-preferred"

    result = materialize_sec_four_factors(
        _features_with_cik(datetime(2025, 2, 3, 21, tzinfo=UTC), cik),
        pd.concat([facts, preferred_q2], ignore_index=True),
        ("sec_earnings_yield",),
    )

    assert result.loc[0, "sec_earnings_yield"] == pytest.approx(0.2)
    evidence = result.loc[0, "sec_earnings_yield_evidence"]
    assert "NetIncomeLoss-q2-preferred" in evidence
    assert "ProfitLoss-q2-ytd" not in evidence
    assert evidence.count("q2") == 1


def test_instant_alias_switch_uses_the_latest_fiscal_period_for_one_issuer() -> None:
    cik = 320_193
    update = datetime(2025, 5, 1, 20, tzinfo=UTC)
    alternate_shares = _fact(
        "CommonStockSharesOutstanding",
        8.0,
        fiscal_period="Q1",
        period_start=date(2025, 3, 31),
        period_end=date(2025, 3, 31),
        filed_at=update,
        accession="alternate-shares-q1",
        unit="shares",
    )
    alternate_shares["cik"] = cik
    alternate_shares["fiscal_year"] = 2025
    facts = pd.concat(
        [_facts_with_cik(cik), pd.DataFrame([alternate_shares])],
        ignore_index=True,
    )
    features = _features_with_cik(datetime(2025, 5, 2, 21, tzinfo=UTC), cik)

    market_cap = materialize_sec_market_cap(features, facts)
    factors = materialize_sec_four_factors(features, facts, ("sec_earnings_yield",))

    assert market_cap.loc[0, "market_cap"] == pytest.approx(400.0)
    assert market_cap.loc[0, "market_cap_accession"] == '["alternate-shares-q1"]'
    assert factors.loc[0, "sec_earnings_yield"] == pytest.approx(0.25)
    assert "alternate-shares-q1" in factors.loc[0, "sec_earnings_yield_evidence"]


def test_amendment_changes_factor_only_at_exact_accepted_time() -> None:
    amendment_at = datetime(2025, 2, 3, 21, tzinfo=UTC)
    facts = _facts(amendment_at=amendment_at)
    before = materialize_sec_four_factors(
        _features(amendment_at.replace(microsecond=0) - pd.Timedelta(microseconds=1)),
        facts,
        ("sec_earnings_yield",),
    )
    at = materialize_sec_four_factors(_features(amendment_at), facts, ("sec_earnings_yield",))

    assert before.loc[0, "sec_earnings_yield"] == pytest.approx(0.2)
    assert at.loc[0, "sec_earnings_yield"] == pytest.approx(0.22)
    assert "amendment" not in before.loc[0, "sec_earnings_yield_evidence"]
    assert "amendment" in at.loc[0, "sec_earnings_yield_evidence"]


def test_market_cap_uses_only_shares_visible_at_each_decision_time() -> None:
    first = datetime(2025, 2, 3, 21, tzinfo=UTC)
    update = datetime(2025, 5, 1, 20, tzinfo=UTC)
    shares_update = _fact(
        "EntityCommonStockSharesOutstanding",
        8,
        fiscal_period="Q1",
        period_start=date(2025, 3, 31),
        period_end=date(2025, 3, 31),
        filed_at=update,
        accession="shares-update",
        unit="shares",
    )
    features = pd.concat(
        [_features(first), _features(update)],
        ignore_index=True,
    )

    result = materialize_sec_market_cap(
        features,
        pd.concat([_facts(), pd.DataFrame([shares_update])], ignore_index=True),
    )

    assert result["market_cap"].tolist() == pytest.approx([500.0, 400.0])
    assert result["market_cap_available_at"].tolist() == [
        datetime(2025, 2, 1, 19, tzinfo=UTC),
        update,
    ]


@pytest.mark.parametrize("invalid_shares", [0.0, -10.0])
def test_nonpositive_sec_shares_are_missing_valuation_not_zero_market_cap(
    invalid_shares: float,
) -> None:
    facts = _facts()
    facts.loc[facts["unit"].eq("shares"), "value"] = invalid_shares
    result = materialize_sec_market_cap(_features(datetime(2025, 2, 3, 21, tzinfo=UTC)), facts)
    assert pd.isna(result.loc[0, "market_cap"])
    assert pd.isna(result.loc[0, "market_cap_available_at"])
    assert result.loc[0, "market_cap_accession"] == "[]"


def test_nonpositive_sec_shares_do_not_fall_back_to_older_positive_value() -> None:
    update = datetime(2025, 5, 1, 20, tzinfo=UTC)
    bad = _fact(
        "EntityCommonStockSharesOutstanding",
        0.0,
        fiscal_period="Q1",
        period_start=date(2025, 3, 31),
        period_end=date(2025, 3, 31),
        filed_at=update,
        accession="zero-shares-update",
        unit="shares",
    )
    facts = pd.concat([_facts(), pd.DataFrame([bad])], ignore_index=True)
    features = pd.concat(
        [
            _features(datetime(2025, 2, 3, 21, tzinfo=UTC)),
            _features(update),
        ],
        ignore_index=True,
    )
    result = materialize_sec_market_cap(features, facts)
    assert result.loc[0, "market_cap"] == pytest.approx(500.0)
    assert pd.isna(result.loc[1, "market_cap"])


def test_four_factors_do_not_reuse_old_cik_facts_after_ticker_identity_switch() -> None:
    switched_at = datetime(2025, 5, 1, 20, tzinfo=UTC)
    features = pd.concat(
        [
            _features_with_cik(datetime(2025, 2, 3, 21, tzinfo=UTC), 320_193),
            _features_with_cik(datetime(2025, 2, 4, 21, tzinfo=UTC), 999_999),
            _features_with_cik(datetime(2025, 5, 2, 21, tzinfo=UTC), 999_999),
        ],
        ignore_index=True,
    )
    facts = pd.concat(
        [
            _facts_with_cik(320_193),
            _facts_with_cik(999_999, available_at=switched_at, shares=20.0),
        ],
        ignore_index=True,
    )

    result = materialize_sec_four_factors(features, facts, ("sec_earnings_yield",))

    assert result.loc[0, "sec_earnings_yield"] == pytest.approx(0.2)
    assert pd.isna(result.loc[1, "sec_earnings_yield"])
    assert result.loc[1, "sec_earnings_yield_evidence"] == "[]"
    assert result.loc[2, "sec_earnings_yield"] == pytest.approx(0.1)


def test_market_cap_does_not_reuse_old_cik_shares_after_ticker_identity_switch() -> None:
    switched_at = datetime(2025, 5, 1, 20, tzinfo=UTC)
    features = pd.concat(
        [
            _features_with_cik(datetime(2025, 2, 3, 21, tzinfo=UTC), 320_193),
            _features_with_cik(datetime(2025, 2, 4, 21, tzinfo=UTC), 999_999),
            _features_with_cik(datetime(2025, 5, 2, 21, tzinfo=UTC), 999_999),
        ],
        ignore_index=True,
    )
    facts = pd.concat(
        [
            _facts_with_cik(320_193),
            _facts_with_cik(999_999, available_at=switched_at, shares=20.0),
        ],
        ignore_index=True,
    )

    result = materialize_sec_market_cap(features, facts)

    assert result.loc[0, "market_cap"] == pytest.approx(500.0)
    assert pd.isna(result.loc[1, "market_cap"])
    assert result.loc[1, "market_cap_accession"] == "[]"
    assert result.loc[2, "market_cap"] == pytest.approx(1_000.0)


def test_feature_cik_requires_positive_fact_cik_identity() -> None:
    features = _features_with_cik(datetime(2025, 2, 3, 21, tzinfo=UTC), 320_193)

    with pytest.raises(ValueError, match="CIK"):
        materialize_sec_market_cap(features, _facts())

    invalid_facts = _facts_with_cik(320_193)
    invalid_facts["cik"] = 0
    with pytest.raises(ValueError, match="CIK"):
        materialize_sec_market_cap(features, invalid_facts)


def test_null_feature_cik_is_an_explicit_identity_gap_without_ticker_fallback() -> None:
    features = pd.concat(
        [
            _features_with_cik(datetime(2025, 2, 3, 21, tzinfo=UTC), 320_193),
            _features_with_cik(datetime(2025, 2, 4, 21, tzinfo=UTC), 320_193),
            _features_with_cik(datetime(2025, 2, 5, 21, tzinfo=UTC), 999_999),
        ],
        ignore_index=True,
    )
    features.loc[1, "cik"] = pd.NA
    facts = pd.concat(
        [_facts_with_cik(320_193), _facts_with_cik(999_999, shares=20.0)],
        ignore_index=True,
    )

    factors = materialize_sec_four_factors(features, facts, ("sec_earnings_yield",))
    market_cap = materialize_sec_market_cap(features, facts)

    assert factors.loc[0, "sec_earnings_yield"] == pytest.approx(0.2)
    assert pd.isna(factors.loc[1, "sec_earnings_yield"])
    assert factors.loc[1, "sec_earnings_yield_evidence"] == "[]"
    assert factors.loc[2, "sec_earnings_yield"] == pytest.approx(0.1)
    assert market_cap.loc[0, "market_cap"] == pytest.approx(500.0)
    assert pd.isna(market_cap.loc[1, "market_cap"])
    assert market_cap.loc[1, "market_cap_accession"] == "[]"
    assert market_cap.loc[2, "market_cap"] == pytest.approx(1_000.0)


def test_fact_cik_cannot_be_used_without_feature_cik_identity() -> None:
    with pytest.raises(ValueError, match="CIK"):
        materialize_sec_market_cap(
            _features(datetime(2025, 2, 3, 21, tzinfo=UTC)),
            _facts_with_cik(320_193),
        )


@pytest.mark.parametrize("missing_cik", [None, float("nan"), pd.NA])
def test_missing_feature_cik_is_a_no_evidence_boundary(
    missing_cik: object,
) -> None:
    features = pd.concat(
        [
            _features_with_cik(datetime(2025, 2, 3, 21, tzinfo=UTC), 320_193),
            _features(datetime(2025, 2, 4, 21, tzinfo=UTC)).assign(cik=missing_cik),
            _features_with_cik(datetime(2025, 2, 5, 21, tzinfo=UTC), 320_193),
        ],
        ignore_index=True,
    )
    facts = _facts_with_cik(320_193)

    market_cap = materialize_sec_market_cap(features, facts)
    earnings_yield = materialize_sec_four_factors(
        features,
        facts,
        ("sec_earnings_yield",),
    )

    assert market_cap["market_cap"].tolist()[::2] == pytest.approx([500.0, 500.0])
    assert pd.isna(market_cap.loc[1, "market_cap"])
    assert market_cap.loc[1, "market_cap_accession"] == "[]"
    assert earnings_yield["sec_earnings_yield"].tolist()[::2] == pytest.approx([0.2, 0.2])
    assert pd.isna(earnings_yield.loc[1, "sec_earnings_yield"])
    assert earnings_yield.loc[1, "sec_earnings_yield_evidence"] == "[]"
    assert str(market_cap["cik"].dtype) == "Int64"


def test_dual_class_session_keeps_issuer_quality_but_suppresses_price_based_yields() -> None:
    cik = 1_655_204
    shared_session = datetime(2025, 2, 3, 21, tzinfo=UTC)
    single_class_session = datetime(2025, 2, 4, 21, tzinfo=UTC)
    features = pd.concat(
        [
            _features_with_cik(shared_session, cik, close=50.0).assign(ticker="GOOG"),
            _features_with_cik(shared_session, cik, close=55.0).assign(ticker="GOOGL"),
            _features_with_cik(single_class_session, cik, close=60.0).assign(ticker="GOOG"),
        ],
        ignore_index=True,
    )
    facts = pd.concat(
        [_facts_with_cik(cik).assign(ticker=ticker) for ticker in ("GOOG", "GOOGL")],
        ignore_index=True,
    )

    result = materialize_sec_four_factors(
        features,
        facts,
        ("sec_quality", "sec_balance_quality", "sec_earnings_yield", "sec_fcf_yield"),
    )

    shared = result.loc[result["session"].eq(shared_session.date())]
    assert shared["sec_quality"].notna().all()
    assert shared["sec_balance_quality"].notna().all()
    for column in ("sec_earnings_yield", "sec_fcf_yield"):
        assert shared[column].isna().all()
        assert shared[f"{column}_available_at"].isna().all()
        assert shared[f"{column}_filed_at"].isna().all()
        assert shared[f"{column}_period_end"].isna().all()
        assert shared[f"{column}_observed_at"].isna().all()
        assert shared[f"{column}_unit"].isna().all()
        assert shared[f"{column}_accession"].eq("[]").all()
        assert shared[f"{column}_evidence"].eq("[]").all()
    single = result.loc[result["session"].eq(single_class_session.date())].iloc[0]
    assert single["sec_earnings_yield"] == pytest.approx(100.0 / 600.0)
    assert single["sec_fcf_yield"] == pytest.approx(115.0 / 600.0)


def test_dual_class_session_suppresses_market_cap_and_its_evidence() -> None:
    cik = 1_655_204
    shared_session = datetime(2025, 2, 3, 21, tzinfo=UTC)
    single_class_session = datetime(2025, 2, 4, 21, tzinfo=UTC)
    features = pd.concat(
        [
            _features_with_cik(shared_session, cik, close=50.0).assign(ticker="GOOG"),
            _features_with_cik(shared_session, cik, close=55.0).assign(ticker="GOOGL"),
            _features_with_cik(single_class_session, cik, close=60.0).assign(ticker="GOOG"),
        ],
        ignore_index=True,
    )
    facts = pd.concat(
        [_facts_with_cik(cik).assign(ticker=ticker) for ticker in ("GOOG", "GOOGL")],
        ignore_index=True,
    )

    result = materialize_sec_market_cap(features, facts)

    shared = result.loc[result["session"].eq(shared_session.date())]
    assert shared["market_cap"].isna().all()
    assert shared["market_cap_available_at"].isna().all()
    assert shared["market_cap_period_end"].isna().all()
    assert shared["market_cap_accession"].eq("[]").all()
    single = result.loc[result["session"].eq(single_class_session.date())].iloc[0]
    assert single["market_cap"] == pytest.approx(600.0)
    assert single["market_cap_accession"] == '["shares"]'


def test_csv_roundtrip_float_ciks_are_normalized_to_positive_integers() -> None:
    decision_at = datetime(2025, 2, 3, 21, tzinfo=UTC)
    features = _features_with_cik(decision_at, 320_193).astype({"cik": float})
    facts = _facts_with_cik(320_193).astype({"cik": float})

    result = materialize_sec_market_cap(features, facts)

    assert result.loc[0, "cik"] == 320_193
    assert pd.api.types.is_integer_dtype(result["cik"])
    assert result.loc[0, "market_cap"] == pytest.approx(500.0)


@pytest.mark.parametrize(
    "invalid_cik",
    [True, 0.0, -1.0, 320_193.5, float("inf")],
)
def test_feature_cik_rejects_non_positive_non_integral_or_non_finite_values(
    invalid_cik: object,
) -> None:
    features = _features(datetime(2025, 2, 3, 21, tzinfo=UTC)).assign(cik=invalid_cik)

    with pytest.raises(ValueError, match="CIK"):
        materialize_sec_market_cap(features, _facts_with_cik(320_193))


def test_instant_facts_use_amended_financial_filings_but_ignore_later_8k_values() -> None:
    facts = _facts()
    formal_amendment = facts.loc[facts["accession"].eq("shares")].copy()
    formal_amendment["value"] = 12.0
    formal_amendment["form"] = "10-Q/A"
    formal_amendment["filing_date"] = date(2025, 2, 2)
    formal_amendment["accepted_at"] = datetime(2025, 2, 2, 19, tzinfo=UTC)
    formal_amendment["available_at"] = datetime(2025, 2, 2, 19, tzinfo=UTC)
    formal_amendment["period_end"] = date(2025, 1, 31)
    formal_amendment["period_start"] = date(2025, 1, 31)
    formal_amendment["accession"] = "shares-amendment"
    later_8k = formal_amendment.copy()
    later_8k["value"] = 1_000.0
    later_8k["form"] = "8-K"
    later_8k["filing_date"] = date(2025, 2, 3)
    later_8k["accepted_at"] = datetime(2025, 2, 3, 19, tzinfo=UTC)
    later_8k["available_at"] = datetime(2025, 2, 3, 19, tzinfo=UTC)
    later_8k["period_end"] = date(2025, 2, 1)
    later_8k["period_start"] = date(2025, 2, 1)
    later_8k["accession"] = "shares-8k"

    result = materialize_sec_market_cap(
        _features(datetime(2025, 2, 3, 21, tzinfo=UTC)),
        pd.concat([facts, formal_amendment, later_8k], ignore_index=True),
    )

    assert result.loc[0, "market_cap"] == pytest.approx(600.0)
    assert result.loc[0, "market_cap_accession"] == '["shares-amendment"]'


def test_missing_capex_keeps_only_fcf_dependent_factors_null() -> None:
    result = materialize_sec_four_factors(
        _features(datetime(2025, 2, 3, 21, tzinfo=UTC)),
        _facts(include_capex=False),
        ("sec_quality", "sec_earnings_yield", "sec_fcf_yield"),
    )

    assert pd.isna(result.loc[0, "sec_quality"])
    assert result.loc[0, "sec_earnings_yield"] == pytest.approx(0.2)
    assert pd.isna(result.loc[0, "sec_fcf_yield"])


def test_same_filing_comparative_context_uses_latest_period_end() -> None:
    facts = _facts()
    comparative = _fact(
        "RevenueFromContractWithCustomerExcludingAssessedTax",
        180,
        fiscal_period="Q1",
        period_start=date(2023, 1, 1),
        period_end=date(2023, 3, 31),
        filed_at=datetime(2024, 5, 1, 19, tzinfo=UTC),
        accession="RevenueFromContractWithCustomerExcludingAssessedTax-q1",
    )

    result = materialize_sec_four_factors(
        _features(datetime(2025, 2, 3, 21, tzinfo=UTC)),
        pd.concat([facts, pd.DataFrame([comparative])], ignore_index=True),
        ("sec_quality",),
    )

    assert result.loc[0, "sec_quality"] == pytest.approx(
        ((100 / 400) * 0.30 + (100 / 840) * 0.25 + (115 / 840) * 0.25) / 0.80
    )


def test_discrete_income_statement_quarters_derive_q4_from_annual_total() -> None:
    facts = _facts()
    discrete_values = {
        "RevenueFromContractWithCustomerExcludingAssessedTax": {
            "Q2": (date(2024, 4, 1), 210.0),
            "Q3": (date(2024, 7, 1), 210.0),
        },
        "NetIncomeLoss": {
            "Q2": (date(2024, 4, 1), 25.0),
            "Q3": (date(2024, 7, 1), 25.0),
        },
    }
    for tag, periods in discrete_values.items():
        for period, (period_start, value) in periods.items():
            mask = facts["tag"].eq(tag) & facts["fiscal_period"].eq(period)
            facts.loc[mask, "period_start"] = period_start
            facts.loc[mask, "value"] = value

    result = materialize_sec_four_factors(
        _features(datetime(2025, 2, 3, 21, tzinfo=UTC)),
        facts,
        ("sec_quality", "sec_earnings_yield"),
    )

    assert result.loc[0, "sec_quality"] == pytest.approx(
        ((100 / 400) * 0.30 + (100 / 840) * 0.25 + (115 / 840) * 0.25) / 0.80
    )
    assert result.loc[0, "sec_earnings_yield"] == pytest.approx(0.2)


def test_fiscal_year_selection_prefers_full_year_over_q4_context() -> None:
    facts = _facts()
    q4_context = facts.loc[facts["accession"].eq("NetIncomeLoss-fy")].copy()
    q4_context["value"] = 30.0
    q4_context["period_start"] = date(2024, 10, 1)
    q4_context["accession"] = "NetIncomeLoss-fy-q4-context"

    result = materialize_sec_four_factors(
        _features(datetime(2025, 2, 3, 21, tzinfo=UTC)),
        pd.concat([facts, q4_context], ignore_index=True),
        ("sec_earnings_yield",),
    )

    assert result.loc[0, "sec_earnings_yield"] == pytest.approx(0.2)


def test_interim_10q_rows_mislabeled_fy_are_not_treated_as_annual() -> None:
    facts = _facts()
    facts = facts.loc[~facts["accession"].eq("NetIncomeLoss-fy")].copy()
    interim = pd.DataFrame(
        [
            _fact(
                "NetIncomeLoss",
                70.0,
                fiscal_period="FY",
                period_start=date(2024, 1, 1),
                period_end=date(2024, 6, 30),
                filed_at=datetime(2024, 8, 1, 19, tzinfo=UTC),
                accession="NetIncomeLoss-q2-mislabeled-fy",
            ),
            _fact(
                "NetIncomeLoss",
                25.0,
                fiscal_period="FY",
                period_start=date(2024, 4, 1),
                period_end=date(2024, 6, 30),
                filed_at=datetime(2024, 8, 1, 19, tzinfo=UTC),
                accession="NetIncomeLoss-q2-discrete-mislabeled-fy",
            ),
        ]
    )

    result = materialize_sec_four_factors(
        _features(datetime(2024, 8, 2, 19, tzinfo=UTC)),
        pd.concat([facts, interim], ignore_index=True),
        ("sec_earnings_yield",),
    )

    assert pd.isna(result.loc[0, "sec_earnings_yield"])


def test_missing_duration_context_and_foreign_unit_context_are_ignored() -> None:
    facts = _facts()
    missing_start = facts.loc[facts["accession"].eq("NetIncomeLoss-q1")].copy()
    missing_start["period_start"] = None
    missing_start["filing_date"] = date(2024, 5, 2)
    missing_start["accepted_at"] = datetime(2024, 5, 2, 19, tzinfo=UTC)
    missing_start["available_at"] = datetime(2024, 5, 2, 19, tzinfo=UTC)
    missing_start["accession"] = "NetIncomeLoss-q1-dimension"
    foreign_debt = facts.loc[facts["accession"].eq("debt-current")].copy()
    foreign_debt["unit"] = "EUR"
    foreign_debt["accession"] = "debt-current-foreign-unit"

    result = materialize_sec_four_factors(
        _features(datetime(2025, 2, 3, 21, tzinfo=UTC)),
        pd.concat([facts, missing_start, foreign_debt], ignore_index=True),
        ("sec_balance_quality", "sec_earnings_yield"),
    )

    assert result.loc[0, "sec_balance_quality"] == pytest.approx(-0.25)
    assert result.loc[0, "sec_earnings_yield"] == pytest.approx(0.2)


def test_value_equivalent_official_contexts_are_selected_deterministically() -> None:
    facts = _facts()
    amendment = facts.loc[facts["accession"].eq("NetIncomeLoss-q1")].copy()
    amendment["form"] = "10-Q/A"
    amendment["accession"] = "NetIncomeLoss-q1-amendment"
    equivalent_period = facts.loc[facts["accession"].eq("NetIncomeLoss-q1")].copy()
    equivalent_period["period_start"] = date(2024, 1, 2)

    result = materialize_sec_four_factors(
        _features(datetime(2025, 2, 3, 21, tzinfo=UTC)),
        pd.concat([facts, amendment, equivalent_period], ignore_index=True),
        ("sec_earnings_yield",),
    )

    assert result.loc[0, "sec_earnings_yield"] == pytest.approx(0.2)


def test_same_priority_accessions_and_currency_mismatch_fail_closed() -> None:
    facts = _facts()
    duplicate = facts.loc[facts["accession"].eq("NetIncomeLoss-fy")].copy()
    duplicate["accession"] = "NetIncomeLoss-fy-other"
    duplicate["value"] = 101.0
    with pytest.raises(ValueError, match="ambiguous"):
        materialize_sec_four_factors(
            _features(datetime(2025, 2, 3, 21, tzinfo=UTC)),
            pd.concat([facts, duplicate], ignore_index=True),
            ("sec_earnings_yield",),
        )

    wrong_unit = facts.copy()
    wrong_unit.loc[wrong_unit["tag"].eq("NetIncomeLoss"), "unit"] = "EUR"
    with pytest.raises(ValueError, match="unit"):
        materialize_sec_four_factors(
            _features(datetime(2025, 2, 3, 21, tzinfo=UTC)),
            wrong_unit,
            ("sec_earnings_yield",),
        )


def test_unchanged_sec_disclosure_state_is_materialized_once_per_ticker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    flow_calls = 0
    instant_calls = 0
    original_flow = sec_factor_research._flow_value
    original_instant = sec_factor_research._instant_value

    def counted_flow(*args: object, **kwargs: object):  # type: ignore[no-untyped-def]
        nonlocal flow_calls
        flow_calls += 1
        return original_flow(*args, **kwargs)

    def counted_instant(*args: object, **kwargs: object):  # type: ignore[no-untyped-def]
        nonlocal instant_calls
        instant_calls += 1
        return original_instant(*args, **kwargs)

    monkeypatch.setattr(sec_factor_research, "_flow_value", counted_flow)
    monkeypatch.setattr(sec_factor_research, "_instant_value", counted_instant)
    features = pd.concat(
        [
            _features(datetime(2025, 2, day, 21, tzinfo=UTC)).assign(close=close)
            for day, close in ((3, 50.0), (4, 55.0), (5, 60.0))
        ],
        ignore_index=True,
    )

    irrelevant = _fact(
        "OperatingLeaseCost",
        999.0,
        fiscal_period="FY",
        period_start=date(2024, 1, 1),
        period_end=date(2024, 12, 31),
        filed_at=datetime(2025, 2, 4, 19, tzinfo=UTC),
        accession="irrelevant-disclosure",
        form="10-K",
    )
    shares_update = _fact(
        "EntityCommonStockSharesOutstanding",
        11.0,
        fiscal_period="Q4",
        period_start=date(2025, 2, 4),
        period_end=date(2025, 2, 4),
        filed_at=datetime(2025, 2, 4, 19, tzinfo=UTC),
        accession="shares-update",
        unit="shares",
    )
    result = materialize_sec_four_factors(
        features,
        pd.concat(
            [_facts(), pd.DataFrame([irrelevant, shares_update])],
            ignore_index=True,
        ),
        tuple(sorted(sec_factor_research.SEC_FOUR_FACTOR_COLUMNS)),
    )

    assert flow_calls == 4
    assert instant_calls == 5
    assert result["sec_earnings_yield"].tolist() == pytest.approx(
        [0.2, 100.0 / 605.0, 100.0 / 660.0]
    )
