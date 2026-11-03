"""Exact, source-bound bank annual financial observations, not PIT admission.

Only primary consolidated statements with an explicit annual cover period,
comparative columns and disclosed USD scale are supported. Unknown/scanned or
ambiguous layouts fail closed; a note subtotal is never a primary asset value.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from io import BytesIO

from pdfminer.high_level import extract_pages
from pdfminer.layout import LAParams, LTAnno, LTChar, LTTextLine
from pypdf import PdfReader

from us_stock_quant.infrastructure.fdic_securities_originals_v2 import (
    FdicSecuritiesOriginal,
    FdicSecuritiesOriginalStore,
)

_BALANCE = {"consolidatedbalancesheets", "consolidatedstatementsoffinancialcondition"}
_INCOME = {
    "consolidatedstatementsofincome",
    "consolidatedstatementsofincomeandcomprehensiveincome",
}
_FIELDS = {
    "totalassets": "Assets",
    "totalliabilities": "Liabilities",
    "totalshareholdersequity": "StockholdersEquity",
    "totalstockholdersequity": "StockholdersEquity",
    "netincome": "NetIncomeLoss",
    "netincomeavailabletocommonshareholders": "NetIncomeAvailableToCommon",
}
_NUMBER = re.compile(r"\(?-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?\)?")


def _letters(value: str) -> str:
    return re.sub(r"[^a-z]", "", value.lower())


def _layout_text(pdf: bytes, page_number: int) -> str:
    """Use mature Form-XObject geometry, including the visible page boundary.

    Some originals paint the header date last and contain alternate headers far
    outside the page. Content-stream reading order is not rendered table order.
    pdfminer handles transformations; only its visible text lines are consumed.
    """
    layout = next(
        extract_pages(
            BytesIO(pdf),
            page_numbers=[page_number - 1],
            laparams=LAParams(all_texts=True, boxes_flow=None, char_margin=100),
        )
    )
    x0, y0, x1, y1 = layout.bbox
    lines = []

    def visit(item):
        if isinstance(item, LTTextLine):
            chars = [
                char.get_text()
                for char in item
                if isinstance(char, LTAnno)
                or (
                    isinstance(char, LTChar)
                    and x0 <= char.x0 <= char.x1 <= x1
                    and y0 <= char.y0 <= char.y1 <= y1
                )
            ]
            text = "".join(chars).strip()
            if text:
                lines.append((item.y1, item.x0, text))
        elif hasattr(item, "__iter__"):
            for child in item:
                visit(child)

    visit(layout)
    text = "\n".join(line[2] for line in sorted(lines, key=lambda line: (-line[0], line[1])))
    if len(text) > 256 * 1024:
        raise ValueError("FDIC annual layout text limit exceeded")
    return unicodedata.normalize("NFKC", text)


@dataclass(frozen=True, slots=True)
class FdicAnnualFinancialFact:
    field: str
    period_start: date | None
    period_end: date
    value: Decimal
    disclosed_quantum: Decimal
    disclosed_scale: int
    pdf_page: int
    source_checksum: str
    pdf_sha256: str
    page_text_sha256: str
    unit: str = "USD"


@dataclass(frozen=True, slots=True)
class FdicAnnualFinancials:
    ticker: str
    cik: int
    filing_id: int
    report_period_end: date
    source_checksum: str
    facts: tuple[FdicAnnualFinancialFact, ...]
    content_checksum: str
    metadata_period_disagrees: bool
    point_in_time_qualified: bool = False


def annual_financial_payload(annual: FdicAnnualFinancials) -> dict:
    """Stable exact representation; Decimal amounts never pass through float."""
    return {
        "schema_version": 1,
        "parser_version": "fdic-annual-primary-statements-v2.3",
        "ticker": annual.ticker,
        "cik": annual.cik,
        "filing_id": annual.filing_id,
        "report_period_end": annual.report_period_end.isoformat(),
        "source_checksum": annual.source_checksum,
        "metadata_period_disagrees": annual.metadata_period_disagrees,
        "point_in_time_qualified": False,
        "facts": [
            {
                "field": fact.field,
                "period_start": fact.period_start.isoformat() if fact.period_start else None,
                "period_end": fact.period_end.isoformat(),
                "value": str(fact.value),
                "disclosed_quantum": str(fact.disclosed_quantum),
                "disclosed_scale": fact.disclosed_scale,
                "pdf_page": fact.pdf_page,
                "source_checksum": fact.source_checksum,
                "pdf_sha256": fact.pdf_sha256,
                "page_text_sha256": fact.page_text_sha256,
                "unit": fact.unit,
            }
            for fact in annual.facts
        ],
    }


def _amounts(line: str, columns: int) -> tuple[str, tuple[Decimal, ...]] | None:
    first = re.search(r"[\d]", line)
    if first is None:
        return None
    label = _letters(line[: first.start()])
    field = _FIELDS.get(label)
    if field is None:
        return None
    # Include an opening sign/parenthesis that precedes the first digit.
    prefix = line[: first.start()]
    start = first.start()
    if prefix.rstrip().endswith(("(", "-")):
        start = len(prefix.rstrip()) - 1
    raw = re.sub(r"(?<=\d)\s*,\s*(?=\d)", ",", line[start:])
    matches = list(_NUMBER.finditer(raw))
    leftover = _NUMBER.sub("", raw)
    if len(matches) != columns or re.sub(r"[\s$]", "", leftover):
        raise ValueError("FDIC annual amount columns are ambiguous")
    values = []
    for match in matches:
        text = match.group().replace(",", "")
        if text.startswith("(") != text.endswith(")") or text.startswith("(-"):
            raise ValueError("FDIC annual monetary sign is ambiguous")
        values.append(-Decimal(text[1:-1]) if text.startswith("(") else Decimal(text))
    return field, tuple(values)


def _statement(
    original: FdicSecuritiesOriginal,
    text: str,
    page: int,
    year: int,
    *,
    income: bool,
) -> tuple[FdicAnnualFinancialFact, ...]:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    expected_name = "firstrepublicbank" if original.reference.ticker == "FRC" else "signaturebank"
    if expected_name not in _letters(" ".join(lines[:8])):
        raise ValueError("FDIC annual primary statement bank identity disagrees")
    body_labels = {"interestincome", "interestanddividendincome"} if income else {"assets"}
    boundary = next((i for i, line in enumerate(lines) if _letters(line) in body_labels), None)
    if boundary is None or not 1 <= boundary <= 14:
        raise ValueError("FDIC annual primary table header boundary is absent")
    header_lines = lines[:boundary]
    header = " ".join(header_lines).lower()
    compact = re.sub(r"\s", "", header)
    scales = [
        scale for word, scale in (("inthousands", 1000), ("inmillions", 1000000)) if word in compact
    ]
    if len(scales) != 1 or "december31" not in compact:
        raise ValueError("FDIC annual statement unit or calendar period is unsupported")
    year_rows = [tuple(map(int, re.findall(r"\b(?:19|20)\d{2}\b", line))) for line in header_lines]
    years = next((row for row in year_rows if len(row) >= 2), ())
    if not years or years != tuple(range(year, year - len(years), -1)) or len(years) > 3:
        raise ValueError("FDIC annual comparative-year columns disagree")
    scale = scales[0]
    facts = {}
    pdf_hash = hashlib.sha256(original.pdf).hexdigest()
    text_hash = hashlib.sha256(text.encode()).hexdigest()
    allowed = (
        {"NetIncomeLoss", "NetIncomeAvailableToCommon"}
        if income
        else {"Assets", "Liabilities", "StockholdersEquity"}
    )
    for line in lines:
        parsed = _amounts(line, len(years))
        if parsed is None:
            continue
        field, values = parsed
        if field not in allowed:
            continue
        for column_year, value in zip(years, values, strict=True):
            fact = FdicAnnualFinancialFact(
                field,
                date(column_year, 1, 1) if income else None,
                date(column_year, 12, 31),
                value * scale,
                Decimal(10) ** value.as_tuple().exponent * scale,
                scale,
                page,
                original.content_checksum,
                pdf_hash,
                text_hash,
            )
            key = field, column_year
            if key in facts and facts[key] != fact:
                raise ValueError("FDIC annual primary statement contains conflicting amounts")
            facts[key] = fact
    required = {"NetIncomeLoss"} if income else allowed
    if any((field, column_year) not in facts for field in required for column_year in years):
        raise ValueError("FDIC annual primary financial amounts are incomplete")
    if not income:
        for column_year in years:
            assets, liabilities, equity = (
                facts[field, column_year]
                for field in ("Assets", "Liabilities", "StockholdersEquity")
            )
            if assets.value <= 0 or liabilities.value < 0:
                raise ValueError("FDIC annual balance sheet totals are invalid")
            # Quantization intervals come from the disclosed precision, not a
            # guessed percentage tolerance or a revision-reconciliation rule.
            bound = (
                assets.disclosed_quantum + liabilities.disclosed_quantum + equity.disclosed_quantum
            ) / 2
            if abs(assets.value - liabilities.value - equity.value) > bound:
                raise ValueError("FDIC annual accounting equality fails at disclosed precision")
    return tuple(facts[key] for key in sorted(facts))


def parse_fdic_annual_financials(original: FdicSecuritiesOriginal) -> FdicAnnualFinancials:
    FdicSecuritiesOriginalStore._validate(original)
    try:
        reader = PdfReader(BytesIO(original.pdf), strict=True)
        if reader.is_encrypted or not 1 <= len(reader.pages) <= 600:
            raise ValueError("encrypted or excessive PDF")
        texts = []
        for page in reader.pages:
            contents = page.get_contents()
            if contents is not None and len(contents.get_data()) > 8 * 1024 * 1024:
                raise ValueError("PDF content stream limit")
            text = unicodedata.normalize("NFKC", page.extract_text() or "")
            if len(text) > 256 * 1024:
                raise ValueError("PDF page text limit")
            texts.append(text)
        cover = re.sub(r"[\u2010-\u2015\u2212]", "-", " ".join(texts[:2]))
        cover = re.sub(r"\s+", "", cover).lower()
        match = re.search(r"forthefiscalyearendeddecember31,?(\d{4})", cover)
        if "form10-k" not in cover or "form10-q" in cover or match is None:
            raise ValueError("annual cover period/form absent")
        year = int(match[1])
        end = date(year, 12, 31)
        if end >= original.created_at.date():
            raise ValueError("annual report period follows the original version")
        selected = {"balance": [], "income": []}
        for page, text in enumerate(texts, 1):
            headings = {_letters(line) for line in text.splitlines()[:8]}
            expected_name = (
                "firstrepublicbank" if original.reference.ticker == "FRC" else "signaturebank"
            )
            if expected_name not in _letters(" ".join(text.splitlines()[:8])):
                continue
            for kind, accepted in (("balance", _BALANCE), ("income", _INCOME)):
                if headings & (accepted | {heading * 2 for heading in accepted}):
                    selected[kind].append(
                        _statement(
                            original,
                            _layout_text(original.pdf, page),
                            page,
                            year,
                            income=kind == "income",
                        )
                    )
        if len(selected["balance"]) != 1 or len(selected["income"]) != 1:
            raise ValueError("primary annual statements absent or ambiguous")
        facts = tuple(
            sorted(
                (*selected["balance"][0], *selected["income"][0]),
                key=lambda fact: (fact.field, fact.period_end),
            )
        )
        annual = FdicAnnualFinancials(
            original.reference.ticker,
            original.reference.cik,
            original.filing_id,
            end,
            original.content_checksum,
            facts,
            "",
            json.loads(original.metadata)["instFyEndDte"] != end.isoformat(),
        )
        payload = json.dumps(
            annual_financial_payload(annual), sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
        from dataclasses import replace

        return replace(annual, content_checksum=hashlib.sha256(payload).hexdigest())
    except Exception as error:
        if isinstance(error, ValueError) and str(error).startswith("FDIC annual"):
            raise
        raise ValueError("FDIC annual PDF/cover/primary-statement validation failed") from error


__all__ = [
    "FdicAnnualFinancialFact",
    "FdicAnnualFinancials",
    "annual_financial_payload",
    "parse_fdic_annual_financials",
]
