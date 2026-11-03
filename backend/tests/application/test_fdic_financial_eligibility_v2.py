from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from tests.infrastructure.test_fdic_annual_financial_v2 import source
from us_stock_quant.application.fdic_financial_eligibility_v2 import (
    eligible_fdic_financials,
    observe_fdic_public_document,
)
from us_stock_quant.infrastructure.fdic_annual_financial_v2 import parse_fdic_annual_financials


def test_archive_and_attachment_dates_do_not_prove_historical_publication():
    original = source()
    annual = parse_fdic_annual_financials(original)
    result = eligible_fdic_financials(
        annual,
        original=original,
        decision_at=datetime(2023, 3, 2, tzinfo=UTC),
        publication_evidence=None,
    )
    assert result.facts == ()
    assert result.block_reason == "historical_publication_unproven"


def test_actual_public_observation_is_not_backdated_to_submission_or_comparative_year():
    original = source()
    annual = parse_fdic_annual_financials(original)
    proof = observe_fdic_public_document(original)
    early = eligible_fdic_financials(
        annual,
        original=original,
        decision_at=original.observed_at - timedelta(seconds=1),
        publication_evidence=proof,
    )
    assert early.facts == ()
    assert early.block_reason == "public_observation_after_decision"
    result = eligible_fdic_financials(
        annual,
        original=original,
        decision_at=original.observed_at,
        publication_evidence=proof,
    )
    assert result.block_reason is None
    assert len(result.facts) == 12
    assert all(fact.available_at == original.observed_at for fact in result.facts)
    assert min(fact.fact.period_end.year for fact in result.facts) == 2020
    assert result.historical_publication_verified is False


@pytest.mark.parametrize("change", ["source", "pdf", "time", "kind"])
def test_public_observation_cannot_be_forged_or_attached_to_another_version(change):
    original = source()
    proof = observe_fdic_public_document(original)
    changes = {
        "source": {"source_checksum": "b" * 64},
        "pdf": {"pdf_sha256": "b" * 64},
        "time": {"available_at": original.created_at},
        "kind": {"kind": "original_first_publication"},
    }
    with pytest.raises(ValueError, match="FDIC financial eligibility"):
        eligible_fdic_financials(
            parse_fdic_annual_financials(original),
            original=original,
            decision_at=original.observed_at,
            publication_evidence=replace(proof, **changes[change]),
        )


def test_naive_decision_time_is_not_assumed_to_be_utc():
    original = source()
    with pytest.raises(ValueError, match="FDIC financial eligibility"):
        eligible_fdic_financials(
            parse_fdic_annual_financials(original),
            original=original,
            decision_at=datetime(2026, 10, 9),
            publication_evidence=None,
        )


@pytest.mark.parametrize("change", ["value", "qualified"])
def test_changed_financial_observations_are_not_admitted(change):
    original = source()
    annual = parse_fdic_annual_financials(original)
    if change == "value":
        annual = replace(annual, facts=(replace(annual.facts[0], value=0), *annual.facts[1:]))
    else:
        annual = replace(annual, point_in_time_qualified=0)
    with pytest.raises(ValueError, match="FDIC financial eligibility"):
        eligible_fdic_financials(
            annual,
            original=original,
            decision_at=original.observed_at,
            publication_evidence=observe_fdic_public_document(original),
        )
