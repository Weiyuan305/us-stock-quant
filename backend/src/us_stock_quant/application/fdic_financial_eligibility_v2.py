"""Source-version-bound availability, without fabricated historical releases.

The current FDIC capture proves the document was public when retrieved. It
does not prove the exact document version was public on its creation date.
Until a historical release-audit adapter exists, only actual observation is
supported, never a caller-supplied or inferred historical publication date.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime

from us_stock_quant.infrastructure.fdic_annual_financial_v2 import (
    FdicAnnualFinancialFact,
    FdicAnnualFinancials,
    parse_fdic_annual_financials,
)
from us_stock_quant.infrastructure.fdic_securities_originals_v2 import (
    FdicSecuritiesOriginal,
    FdicSecuritiesOriginalStore,
)


@dataclass(frozen=True, slots=True)
class FdicPublicObservation:
    source_checksum: str
    pdf_sha256: str
    metadata_sha256: str
    available_at: datetime
    kind: str
    content_checksum: str


@dataclass(frozen=True, slots=True)
class AvailableFdicFinancialFact:
    fact: FdicAnnualFinancialFact
    available_at: datetime
    availability_evidence_checksum: str


@dataclass(frozen=True, slots=True)
class FdicFinancialEligibility:
    facts: tuple[AvailableFdicFinancialFact, ...]
    block_reason: str | None
    historical_publication_verified: bool = False


def observe_fdic_public_document(original: FdicSecuritiesOriginal) -> FdicPublicObservation:
    FdicSecuritiesOriginalStore._validate(original)
    payload = {
        "source_checksum": original.content_checksum,
        "pdf_sha256": hashlib.sha256(original.pdf).hexdigest(),
        "metadata_sha256": hashlib.sha256(original.metadata).hexdigest(),
        "available_at": original.observed_at.astimezone(UTC).isoformat(),
        "kind": "observed_public_document",
    }
    checksum = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return FdicPublicObservation(
        original.content_checksum,
        payload["pdf_sha256"],
        payload["metadata_sha256"],
        original.observed_at.astimezone(UTC),
        payload["kind"],
        checksum,
    )


def eligible_fdic_financials(
    annual: FdicAnnualFinancials,
    *,
    original: FdicSecuritiesOriginal,
    decision_at: datetime,
    publication_evidence: FdicPublicObservation | None,
) -> FdicFinancialEligibility:
    try:
        if (
            type(decision_at) is not datetime
            or decision_at.tzinfo is None
            or decision_at.utcoffset() is None
            or not isinstance(annual, FdicAnnualFinancials)
            or annual.point_in_time_qualified is not False
            or annual != parse_fdic_annual_financials(original)
        ):
            raise ValueError("financial projection or decision time disagrees")
        if publication_evidence is None:
            return FdicFinancialEligibility((), "historical_publication_unproven")
        # Rebuild from verified raw source bytes, not a 'verified' boolean or a
        # manually editable release date. This exact version has one observation.
        expected = observe_fdic_public_document(original)
        if publication_evidence != expected:
            raise ValueError("public observation identity/version/time disagrees")
        if expected.available_at > decision_at:
            return FdicFinancialEligibility((), "public_observation_after_decision")
        return FdicFinancialEligibility(
            tuple(
                AvailableFdicFinancialFact(
                    fact,
                    expected.available_at,
                    expected.content_checksum,
                )
                for fact in annual.facts
            ),
            None,
        )
    except (ValueError, TypeError, AttributeError) as error:
        raise ValueError("FDIC financial eligibility validation failed") from error


__all__ = [
    "AvailableFdicFinancialFact",
    "FdicFinancialEligibility",
    "FdicPublicObservation",
    "eligible_fdic_financials",
    "observe_fdic_public_document",
]
