from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

import pandas as pd
import pytest

from us_stock_quant.application.sec_factor_research import (
    FOUR_FACTOR_RECIPES,
    SecFourFactorCandidateService,
    materialize_sec_four_factors,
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
