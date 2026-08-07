import httpx

from us_stock_quant.infrastructure.treasury_provider import TreasuryRateProvider

TREASURY_XML = """<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"
      xmlns:d="http://schemas.microsoft.com/ado/2007/08/dataservices"
      xmlns:m="http://schemas.microsoft.com/ado/2007/08/dataservices/metadata">
  <entry><content type="application/xml"><m:properties>
    <d:NEW_DATE>2026-08-06T00:00:00</d:NEW_DATE>
    <d:BC_3MONTH>4.21</d:BC_3MONTH>
    <d:BC_10YEAR>3.89</d:BC_10YEAR>
  </m:properties></content></entry>
</feed>"""


def test_treasury_mapping_extracts_bill_and_ten_year_rates() -> None:
    frame = TreasuryRateProvider.map_xml(TREASURY_XML)

    assert set(frame["term"]) == {"3M", "10Y"}
    assert frame["value"].between(0, 25).all()
    assert frame["observation_date"].astype(str).unique().tolist() == ["2026-08-06"]


def test_treasury_rates_combines_official_bill_and_curve_responses() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=TREASURY_XML, request=request)

    frame = TreasuryRateProvider(transport=httpx.MockTransport(handler)).rates(2026)

    assert set(frame["term"]) == {"3M", "10Y"}
    assert frame["provider"].eq("us-treasury").all()
    assert len(frame.attrs["source_urls"]) == 2
