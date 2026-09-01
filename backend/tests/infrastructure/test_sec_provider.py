from datetime import UTC, date, datetime

import httpx
import pytest

from us_stock_quant.infrastructure.provider_errors import ProviderError
from us_stock_quant.infrastructure.sec_provider import SecFundamentalProvider

DECISION = datetime(2026, 3, 1, tzinfo=UTC)
TICKERS = {"0": {"cik_str": 320193, "ticker": "AAPL", "title": "Apple Inc."}}
COMPANY_FACTS = {
    "cik": 320193,
    "entityName": "Apple Inc.",
    "facts": {
        "us-gaap": {
            "NetIncomeLoss": {
                "units": {
                    "USD": [
                        {
                            "start": "2025-01-01",
                            "end": "2025-03-31",
                            "val": 10,
                            "fy": 2025,
                            "fp": "Q1",
                            "form": "10-Q",
                            "filed": "2025-05-01",
                            "accn": "a",
                            "frame": "CY2025Q1",
                        },
                        {
                            "start": "2025-01-01",
                            "end": "2025-06-30",
                            "val": 21,
                            "fy": 2025,
                            "fp": "Q2",
                            "form": "10-Q",
                            "filed": "2025-08-01",
                            "accn": "b",
                            "frame": "CY2025Q2",
                        },
                        {
                            "start": "2025-01-01",
                            "end": "2025-09-30",
                            "val": 33,
                            "fy": 2025,
                            "fp": "Q3",
                            "form": "10-Q",
                            "filed": "2025-11-01",
                            "accn": "c",
                            "frame": "CY2025Q3",
                        },
                        {
                            "start": "2025-01-01",
                            "end": "2025-12-31",
                            "val": 50,
                            "fy": 2025,
                            "fp": "FY",
                            "form": "10-K",
                            "filed": "2026-02-01",
                            "accn": "d",
                            "frame": "CY2025",
                        },
                    ]
                }
            }
        }
    },
}


def test_sec_provider_declares_user_agent_and_maps_companyfacts() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        payload = TICKERS if request.url.path.endswith("company_tickers.json") else COMPANY_FACTS
        return httpx.Response(200, json=payload, request=request)

    provider = SecFundamentalProvider(
        "Northstar research@example.com",
        transport=httpx.MockTransport(handler),
        sleeper=lambda _: None,
    )
    frame = provider.fundamentals(["AAPL"], DECISION, {"AAPL": 200.0})

    assert requests[0].headers["user-agent"] == "Northstar research@example.com"
    assert frame.loc[0, "ticker"] == "AAPL"
    assert frame.loc[0, "provider"] == "sec-edgar"
    assert frame.loc[0, "available_at"] <= DECISION


def test_one_companyfacts_response_builds_current_and_complete_history() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        payload = TICKERS if request.url.path.endswith("company_tickers.json") else COMPANY_FACTS
        return httpx.Response(200, json=payload, request=request)

    provider = SecFundamentalProvider(
        "Northstar research@example.com",
        transport=httpx.MockTransport(handler),
        sleeper=lambda _: None,
    )

    current, facts = provider.fundamentals_with_facts(["AAPL"], DECISION, {"AAPL": 200.0})

    assert len([request for request in requests if "companyfacts" in request.url.path]) == 1
    assert current.loc[0, "provider"] == "sec-edgar"
    assert facts.columns.tolist() == [
        "ticker",
        "tag",
        "value",
        "unit",
        "period_start",
        "period_end",
        "fiscal_year",
        "fiscal_period",
        "form",
        "filing_date",
        "accepted_at",
        "available_at",
        "accession",
    ]
    assert facts["accession"].tolist() == ["a", "b", "c", "d"]
    assert facts["available_at"].map(lambda value: value.tzinfo is not None).all()
    assert facts.iloc[0]["filing_date"] == date(2025, 5, 1)
    assert facts.iloc[0]["accepted_at"] is None
    assert facts.iloc[0]["available_at"] == datetime(2025, 5, 2, 4, tzinfo=UTC)
    assert "summary" not in facts.columns
    assert "raw" not in facts.columns


def test_sec_evidence_bundle_preserves_raw_pages_and_excludes_future_facts() -> None:
    future_payload = {
        **COMPANY_FACTS,
        "facts": {
            "us-gaap": {
                "NetIncomeLoss": {
                    "units": {
                        "USD": [
                            *COMPANY_FACTS["facts"]["us-gaap"]["NetIncomeLoss"]["units"]["USD"],
                            {
                                "start": "2026-01-01",
                                "end": "2026-03-31",
                                "val": 99,
                                "fy": 2026,
                                "fp": "Q1",
                                "form": "10-Q",
                                "filed": "2026-05-01",
                                "accn": "future",
                                "frame": "CY2026Q1",
                            },
                        ]
                    }
                }
            }
        },
    }

    def handler(request: httpx.Request) -> httpx.Response:
        payload = TICKERS if request.url.path.endswith("company_tickers.json") else future_payload
        return httpx.Response(200, json=payload, request=request)

    provider = SecFundamentalProvider(
        "Northstar research@example.com",
        transport=httpx.MockTransport(handler),
        sleeper=lambda _: None,
        clock=lambda: DECISION,
    )
    bundle = provider.fundamentals_with_evidence(["AAPL"], DECISION, {"AAPL": 200.0})

    assert [page.kind for page in bundle.pages] == ["ticker_map", "company_facts"]
    assert [page.cik for page in bundle.pages] == [None, 320193]
    assert bundle.received_at == DECISION
    assert "future" not in bundle.facts["accession"].tolist()
    assert bundle.facts["available_at"].le(DECISION).all()


def test_sec_fact_identity_deduplicates_exact_companyfacts_entries() -> None:
    duplicated = {
        **COMPANY_FACTS,
        "facts": {
            "us-gaap": {
                "NetIncomeLoss": {
                    "units": {
                        "USD": [
                            *COMPANY_FACTS["facts"]["us-gaap"]["NetIncomeLoss"]["units"]["USD"],
                            COMPANY_FACTS["facts"]["us-gaap"]["NetIncomeLoss"]["units"]["USD"][0],
                        ]
                    }
                }
            }
        },
    }

    facts = SecFundamentalProvider.map_company_facts("AAPL", duplicated)

    assert [fact.accession for fact in facts] == ["a", "b", "c", "d"]


def test_sec_fact_dedup_retains_rows_that_differ_in_value_unit_or_period() -> None:
    original = COMPANY_FACTS["facts"]["us-gaap"]["NetIncomeLoss"]["units"]["USD"][0]
    payload = {
        **COMPANY_FACTS,
        "facts": {
            "us-gaap": {
                "NetIncomeLoss": {
                    "units": {
                        "USD": [original, {**original, "val": 11}],
                        "shares": [{**original, "val": 12}],
                    }
                }
            }
        },
    }

    facts = SecFundamentalProvider.map_company_facts("AAPL", payload)

    assert [(fact.value, fact.unit) for fact in facts] == [
        (10.0, "USD"),
        (11.0, "USD"),
        (12.0, "shares"),
    ]


def test_verified_acceptance_timestamp_replaces_conservative_date_only_availability() -> None:
    payload = {
        **COMPANY_FACTS,
        "facts": {
            "us-gaap": {
                "NetIncomeLoss": {
                    "units": {
                        "USD": [
                            {
                                **COMPANY_FACTS["facts"]["us-gaap"]["NetIncomeLoss"]["units"][
                                    "USD"
                                ][0],
                                "accepted": "2025-05-01T16:10:00-04:00",
                            }
                        ]
                    }
                }
            }
        },
    }

    facts = SecFundamentalProvider.map_company_facts("AAPL", payload)

    assert facts[0].filing_date == date(2025, 5, 1)
    assert facts[0].accepted_at == datetime(2025, 5, 1, 20, 10, tzinfo=UTC)
    assert facts[0].available_at == datetime(2025, 5, 1, 20, 10, tzinfo=UTC)


def test_missing_acceptance_uses_next_new_york_calendar_day() -> None:
    facts = SecFundamentalProvider.map_company_facts("AAPL", COMPANY_FACTS)

    assert facts[0].filing_date == date(2025, 5, 1)
    assert facts[0].accepted_at is None
    assert facts[0].available_at == datetime(2025, 5, 2, 4, tzinfo=UTC)


def test_sec_provider_refuses_to_request_without_declared_user_agent() -> None:
    with pytest.raises(ProviderError, match="SEC_USER_AGENT") as captured:
        SecFundamentalProvider("")

    assert captured.value.provider == "sec_edgar"
    assert captured.value.dataset == "company_facts"
