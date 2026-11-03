from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from io import BytesIO

import httpx
import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from us_stock_quant.application.bank_reporting_sources_v2 import fdic_reporting_reference
from us_stock_quant.infrastructure.fdic_annual_financial_v2 import parse_fdic_annual_financials
from us_stock_quant.infrastructure.fdic_securities_originals_v2 import FdicSecuritiesProvider


def pdf_bytes(pages):
    writer = PdfWriter()
    for lines in pages:
        page = writer.add_blank_page(width=612, height=792)
        font = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)})}
        )
        content = DecodedStreamObject()
        commands = ["BT /F1 9 Tf 30 760 Td 13 TL"]
        for line in lines:
            line = line.replace("\u2019", "'")
            escaped = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            commands.append(f"({escaped}) Tj T*")
        content.set_data(("\n".join(commands) + "\nET").encode("ascii"))
        page[NameObject("/Contents")] = writer._add_object(content)
    stream = BytesIO()
    writer.write(stream)
    return stream.getvalue()


def source(pages=None, *, fiscal_metadata="2022-12-31", pdf_override=None):
    pages = pages or [
        ["FIRST REPUBLIC BANK", "FORM 10-K", "For the fiscal year ended December 31, 2022"],
        [
            "FIRST REPUBLIC BANK",
            "CONSOLIDATED BALANCE SHEETS",
            "December 31,",
            "(in millions, except share amounts) 2022 2021",
            "ASSETS",
            "Total Assets .... $212,639 $181,087",
            "Total Liabilities .... 195,193 165,189",
            "Total Shareholders' Equity .... 17,446 15,898",
            "Total Liabilities and Shareholders' Equity .... 212,639 181,087",
        ],
        [
            "FIRST REPUBLIC BANK",
            "CONSOLIDATED STATEMENTS OF INCOME AND COMPREHENSIVE INCOME",
            "Year Ended December 31,",
            "($ in millions, except per share amounts) 2022 2021 2020",
            "INTEREST INCOME",
            "Net income .... 1,665 1,478 1,064",
            "Net income available to common shareholders .... 1,507 1,379 1,005",
            "Net income .... 1,665 1,478 1,064",
        ],
    ]
    pdf = pdf_override if pdf_override is not None else pdf_bytes(pages)
    data = {
        "instFlngId": 11265,
        "orgCertNum": 59017,
        "instFincLglName": "FIRST REPUBLIC BANK",
        "locnIssrCtyNme": "SAN FRANCISCO",
        "locnIssrStAbbvNme": "CA",
        "instFlngCmpltCde": "S",
        "instFyEndDte": fiscal_metadata,
        "instFlngForm": {"instFlngFormId": 12, "instFlngFormNme": "Form 10-K~Annual Report"},
        "instFlngAtchList": [
            {
                "instFlngId": 11265,
                "instFlngAtchId": 1,
                "instFlngAtchAmndCde": "O",
                "instFlngAtchDnldInd": "N",
                "instFlngAtchStatCde": "S",
                "instFlngAtchOrglNme": "report.pdf",
                "instFlngAtchSizeQty": len(pdf),
                "instFlngAtchCrteDttm": "2023-03-01T03:21:13+00:00",
                "sysAddRecDttm": "2023-03-01T03:21:13+00:00",
                "sysLstActDttm": "2023-03-01T03:23:22+00:00",
            }
        ],
    }
    provider = FdicSecuritiesProvider(
        transport=httpx.MockTransport(
            lambda request: (
                httpx.Response(200, content=pdf)
                if "/attachment/" in request.url.path
                else httpx.Response(200, json=data)
            )
        )
    )
    return provider.acquire(
        fdic_reporting_reference("FRC"), 11265, observed_at=datetime(2026, 10, 9, tzinfo=UTC)
    )


def test_parses_comparative_primary_amounts_and_keeps_disclosed_precision():
    original = source()
    result = parse_fdic_annual_financials(original)
    assert result.report_period_end == date(2022, 12, 31)
    assert result.point_in_time_qualified is False
    facts = {(fact.field, fact.period_end.year): fact for fact in result.facts}
    assert facts["Assets", 2022].value == Decimal("212639000000")
    assert facts["StockholdersEquity", 2021].value == Decimal("15898000000")
    assert facts["NetIncomeLoss", 2022].value == Decimal("1665000000")
    assert facts["NetIncomeAvailableToCommon", 2022].value == Decimal("1507000000")
    assert facts["Assets", 2022].disclosed_quantum == Decimal("1000000")
    assert facts["Assets", 2022].pdf_page == 2
    assert facts["NetIncomeLoss", 2022].period_start == date(2022, 1, 1)
    assert all(fact.source_checksum == original.content_checksum for fact in result.facts)


def test_report_period_comes_from_cover_not_untrusted_index_fiscal_year():
    assert parse_fdic_annual_financials(
        source(fiscal_metadata="2021-12-31")
    ).report_period_end == date(2022, 12, 31)


def test_note_subtotals_are_not_primary_financial_statements():
    original = source()
    from pypdf import PdfReader

    reader = PdfReader(BytesIO(original.pdf))
    pages = [page.extract_text().splitlines() for page in reader.pages]
    pages.append(
        ["NOTE 12. VARIABLE INTEREST ENTITIES", "Total assets 1 2", "Total shareholders equity 3 4"]
    )

    def project(report):
        return [(fact.field, fact.period_end, fact.value) for fact in report.facts]

    assert project(parse_fdic_annual_financials(source(pages))) == project(
        parse_fdic_annual_financials(original)
    )


@pytest.mark.parametrize(
    "kind",
    [
        "quarterly",
        "wrong_bank",
        "wrong_columns",
        "missing_assets",
        "conflicting_income",
        "bad_equation",
        "unknown_scale",
    ],
)
def test_ambiguous_or_wrong_primary_disclosure_fails_closed(kind):
    from pypdf import PdfReader

    pages = [page.extract_text().splitlines() for page in PdfReader(BytesIO(source().pdf)).pages]
    if kind == "quarterly":
        pages[0][1] = "FORM 10-Q"
    if kind == "wrong_bank":
        pages[1][0] = "ANOTHER BANK"
    if kind == "wrong_columns":
        pages[1][3] = pages[1][3].replace("2022 2021", "2021 2020")
    if kind == "missing_assets":
        pages[1] = [line for line in pages[1] if not line.startswith("Total Assets")]
    if kind == "conflicting_income":
        pages[2][-1] = "Net income .... 2,665 1,478 1,064"
    if kind == "bad_equation":
        pages[1][6] = "Total Liabilities .... 100,000 165,189"
    if kind == "unknown_scale":
        pages[1][3] = pages[1][3].replace("millions", "billions")
    with pytest.raises(ValueError, match="FDIC annual"):
        parse_fdic_annual_financials(source(pages))


def test_thousands_negative_values_and_no_fabricated_common_income():
    from pypdf import PdfReader

    pages = [page.extract_text().splitlines() for page in PdfReader(BytesIO(source().pdf)).pages]
    pages[1][3] = pages[1][3].replace("millions", "thousands")
    pages[2][3] = pages[2][3].replace("millions", "thousands")
    pages[2] = [
        line.replace("1,665", "(1,665)") for line in pages[2] if "available to common" not in line
    ]
    facts = parse_fdic_annual_financials(source(pages)).facts
    assert next(
        fact for fact in facts if fact.field == "NetIncomeLoss" and fact.period_end.year == 2022
    ).value == Decimal("-1665000")
    assert not any(fact.field == "NetIncomeAvailableToCommon" for fact in facts)


def test_tampered_original_is_not_parsed():
    with pytest.raises(ValueError, match="FDIC original"):
        parse_fdic_annual_financials(replace(source(), pdf=source().pdf + b"changed"))


def test_note_reference_with_standalone_statement_name_is_not_a_primary_table():
    from pypdf import PdfReader

    pages = [page.extract_text().splitlines() for page in PdfReader(BytesIO(source().pdf)).pages]
    pages.append(["NOTE 4. BORROWINGS", "Consolidated Statements of Financial Condition."])
    assert len(parse_fdic_annual_financials(source(pages)).facts) == 12


def test_header_reading_order_comes_from_geometry_not_content_stream_order():
    from pypdf import PdfReader

    reader = PdfReader(BytesIO(source().pdf))
    writer = PdfWriter()
    writer.append(reader)
    # The date is painted above the year columns, but its PDF command occurs
    # after the table body, as in the archived 2015/2016 Signature originals.
    for index, date_line in [(1, "December 31,"), (2, "Year Ended December 31,")]:
        page = writer.pages[index]
        raw = page.get_contents().get_data()
        raw = raw.replace(f"({date_line}) Tj T*".encode(), b"T*")
        raw = raw.replace(b"\nET", b"\n" + b"(Other disclosure) Tj T*\n" * 20 + b"ET")
        raw += f"\nBT /F1 9 Tf 30 734 Td ({date_line}) Tj ET".encode()
        content = DecodedStreamObject()
        content.set_data(raw)
        page[NameObject("/Contents")] = writer._add_object(content)
    stream = BytesIO()
    writer.write(stream)
    assert len(parse_fdic_annual_financials(source(pdf_override=stream.getvalue())).facts) == 12


def test_form_xobject_and_off_canvas_text_do_not_corrupt_primary_headers():
    from pypdf import PdfReader
    from pypdf.generic import ArrayObject, NumberObject

    reader = PdfReader(BytesIO(source().pdf))
    writer = PdfWriter()
    writer.add_page(reader.pages[0])
    for original_page in reader.pages[1:]:
        form = DecodedStreamObject()
        form.set_data(
            original_page.get_contents().get_data()
            + b"\nBT /F1 9 Tf 900 747 Td (ANOTHER BANK) Tj ET"
        )
        form.update(
            {
                NameObject("/Type"): NameObject("/XObject"),
                NameObject("/Subtype"): NameObject("/Form"),
                NameObject("/BBox"): ArrayObject([NumberObject(v) for v in [0, 0, 1200, 792]]),
                NameObject("/Resources"): original_page["/Resources"].clone(writer),
            }
        )
        page = writer.add_blank_page(width=612, height=792)
        page[NameObject("/Resources")] = DictionaryObject(
            {
                NameObject("/XObject"): DictionaryObject(
                    {NameObject("/Fm0"): writer._add_object(form)}
                )
            }
        )
        content = DecodedStreamObject()
        content.set_data(b"q /Fm0 Do Q")
        page[NameObject("/Contents")] = writer._add_object(content)
    stream = BytesIO()
    writer.write(stream)
    result = parse_fdic_annual_financials(source(pdf_override=stream.getvalue()))
    assert len(result.facts) == 12


def test_a_body_note_date_cannot_replace_the_primary_column_period():
    from pypdf import PdfReader

    pages = [page.extract_text().splitlines() for page in PdfReader(BytesIO(source().pdf)).pages]
    pages[1].remove("December 31,")
    pages[1].insert(5, "Loans measured at December 31, 2022 and December 31, 2021")
    with pytest.raises(ValueError, match="FDIC annual"):
        parse_fdic_annual_financials(source(pages))
