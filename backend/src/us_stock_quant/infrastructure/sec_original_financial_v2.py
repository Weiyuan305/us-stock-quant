"""Issuer-level monetary facts from a verified SEC original XBRL instance.

This is deliberately a narrow audit projection, not an XBRL calculation engine.
Only undimensioned, issuer-wide USD facts used by financial v2 are admitted.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from xml.etree import ElementTree

from us_stock_quant.infrastructure.sec_filing_shares_v2 import CollectedFilingShares

_XBRLI = "http://www.xbrl.org/2003/instance"
_TAGS = frozenset(
    {
        "Assets",
        "StockholdersEquity",
        "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
        "NetIncomeLoss",
        "ProfitLoss",
    }
)


@dataclass(frozen=True, slots=True)
class OriginalFinancialFact:
    cik: int
    accession: str
    tag: str
    unit: str
    period_start: date | None
    period_end: date
    value: Decimal
    accepted_at: datetime
    source_sha256: str


def _period(context: ElementTree.Element, accepted_at: datetime) -> tuple[date | None, date]:
    period = context.find(f"{{{_XBRLI}}}period")
    if period is None:
        raise ValueError("SEC monetary period is missing")
    instant = period.find(f"{{{_XBRLI}}}instant")
    start = period.find(f"{{{_XBRLI}}}startDate")
    end = period.find(f"{{{_XBRLI}}}endDate")
    if (instant is not None) == (start is not None and end is not None):
        raise ValueError("SEC monetary period is ambiguous")
    try:
        period_start = date.fromisoformat(start.text or "") if start is not None else None
        period_end = date.fromisoformat(
            (instant.text if instant is not None else end.text) or ""  # type: ignore[union-attr]
        )
    except ValueError as error:
        raise ValueError("SEC monetary period is invalid") from error
    if period_end > accepted_at.date() or (period_start and period_start > period_end):
        raise ValueError("SEC monetary period follows acceptance or is reversed")
    return period_start, period_end


def parse_original_financial_facts(
    collected: CollectedFilingShares,
) -> tuple[OriginalFinancialFact, ...]:
    """Parse exact values only; invalid issuer-level disclosures fail closed."""

    if not isinstance(collected, CollectedFilingShares) or not collected.pages:
        raise ValueError("SEC original financial filing is invalid")
    evidence = collected.evidence
    page = collected.pages[-1]
    payload = page.content
    if (
        page.kind != "extracted_xbrl"
        or page.url != evidence.source_url
        or hashlib.sha256(payload).hexdigest() != evidence.source_sha256
        or page.sha256 != evidence.source_sha256
    ):
        raise ValueError("SEC original financial source hash disagrees")
    if b"<!DOCTYPE" in payload.upper() or b"<!ENTITY" in payload.upper():
        raise ValueError("SEC monetary XBRL DTD is unsupported")
    try:
        root = ElementTree.fromstring(payload)
    except ElementTree.ParseError as error:
        raise ValueError("SEC monetary XBRL is invalid XML") from error
    if root.tag != f"{{{_XBRLI}}}xbrl":
        raise ValueError("SEC monetary XBRL root is invalid")
    accepted_at = evidence.accepted_at.astimezone(UTC)
    targets = [
        item
        for item in root
        if item.tag.startswith("{http://fasb.org/us-gaap/") and item.tag.rsplit("}", 1)[-1] in _TAGS
    ]
    used_contexts = {item.get("contextRef") for item in targets}
    contexts: dict[str, tuple[date | None, date] | None] = {}
    for context in root.findall(f"{{{_XBRLI}}}context"):
        identity = context.get("id")
        if identity not in used_contexts:
            continue
        if not identity or identity in contexts:
            raise ValueError("SEC monetary context is missing or duplicated")
        identifier = context.find(f"{{{_XBRLI}}}entity/{{{_XBRLI}}}identifier")
        if identifier is None or identifier.get("scheme") != "http://www.sec.gov/CIK":
            raise ValueError("SEC monetary context CIK is invalid")
        try:
            matches_cik = int(identifier.text or "") == evidence.cik
        except ValueError:
            matches_cik = False
        if not matches_cik:
            raise ValueError("SEC monetary context CIK disagrees")
        entity = context.find(f"{{{_XBRLI}}}entity")
        if (entity is not None and entity.find(f"{{{_XBRLI}}}segment") is not None) or context.find(
            f"{{{_XBRLI}}}scenario"
        ) is not None:
            contexts[identity] = None
            continue
        contexts[identity] = _period(context, accepted_at)
    units: dict[str, bool] = {}
    for unit in root.findall(f"{{{_XBRLI}}}unit"):
        identity = unit.get("id")
        if not identity or identity in units:
            raise ValueError("SEC monetary unit is missing or duplicated")
        measure = unit.findall(f"{{{_XBRLI}}}measure")
        units[identity] = len(measure) == 1 and (measure[0].text or "").strip() == "iso4217:USD"
    selected: dict[tuple[str, date | None, date], OriginalFinancialFact] = {}
    for item in targets:
        # Nil XBRL elements explicitly say that a value is absent. They are
        # not an issuer-level amount and cannot reconcile a Companyfacts row.
        if item.get("{http://www.w3.org/2001/XMLSchema-instance}nil") == "true":
            continue
        context = contexts.get(item.get("contextRef", ""))
        if context is None:
            if item.get("contextRef") not in contexts:
                raise ValueError("SEC monetary context is missing")
            continue  # A segment or class is not an issuer-wide fact.
        if not units.get(item.get("unitRef", ""), False):
            raise ValueError("SEC monetary fact is not USD")
        try:
            value = Decimal((item.text or "").strip())
        except InvalidOperation as error:
            raise ValueError("SEC monetary numeric value is invalid") from error
        if not value.is_finite():
            raise ValueError("SEC monetary numeric value is invalid")
        period_start, period_end = context
        tag = item.tag.rsplit("}", 1)[-1]
        fact = OriginalFinancialFact(
            evidence.cik,
            evidence.accession,
            tag,
            "USD",
            period_start,
            period_end,
            value,
            accepted_at,
            evidence.source_sha256,
        )
        key = (tag, period_start, period_end)
        prior = selected.get(key)
        if prior is not None and prior.value != fact.value:
            raise ValueError("SEC original filing has conflicting monetary values")
        selected[key] = prior or fact
    return tuple(
        selected[key]
        for key in sorted(selected, key=lambda key: (key[0], key[1] or date.min, key[2]))
    )
