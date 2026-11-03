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

REQUIRED_FACT_TAGS = {
    "Assets",
    "CommonStockSharesOutstanding",
    "EntityCommonStockSharesOutstanding",
    "LongTermDebtAndFinanceLeaseObligationsCurrent",
    "LongTermDebtAndFinanceLeaseObligationsNoncurrent",
    "LongTermDebtCurrent",
    "LongTermDebtNoncurrent",
    "NetCashProvidedByUsedInOperatingActivities",
    "NetIncomeLoss",
    "PaymentsToAcquirePropertyPlantAndEquipment",
    "ProfitLoss",
    "RevenueFromContractWithCustomerExcludingAssessedTax",
    "Revenues",
    "StockholdersEquity",
    "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
}


def _single_fact_definition(tag: str) -> dict[str, object]:
    unit = "shares" if "SharesOutstanding" in tag else "USD"
    return {
        "units": {
            unit: [
                {
                    "start": "2025-01-01",
                    "end": "2025-03-31",
                    "val": 10,
                    "fy": 2025,
                    "fp": "Q1",
                    "form": "10-Q",
                    "filed": "2025-05-01",
                    "accn": f"accession-{tag}",
                    "frame": "CY2025Q1",
                }
            ]
        }
    }


def _company_facts_for_cik(
    cik: int,
    *,
    accession: str,
    filed: str,
    value: float = 10,
) -> dict[str, object]:
    return {
        "cik": cik,
        "entityName": f"Entity {cik}",
        "facts": {
            "us-gaap": {
                "NetIncomeLoss": {
                    "units": {
                        "USD": [
                            {
                                "start": "2025-01-01",
                                "end": "2025-03-31",
                                "val": value,
                                "fy": 2025,
                                "fp": "Q1",
                                "form": "10-Q",
                                "filed": filed,
                                "accn": accession,
                                "frame": "CY2025Q1",
                            }
                        ]
                    }
                }
            }
        },
    }


@pytest.mark.parametrize(
    "tag",
    [
        "SalesRevenueNet",
        "LongTermDebtAndCapitalLeaseObligationsCurrent",
        "LongTermDebtAndCapitalLeaseObligations",
    ],
)
def test_materializes_deprecated_sec_concepts_without_renaming_provenance(tag: str) -> None:
    facts = SecFundamentalProvider.map_company_facts(
        "AAPL",
        {
            "cik": 320193,
            "facts": {"us-gaap": {tag: _single_fact_definition(tag)}},
        },
    )
    assert len(facts) == 1
    assert facts[0].tag == tag
    assert facts[0].accession == f"accession-{tag}"
    assert facts[0].available_at == datetime(2025, 5, 2, 4, tzinfo=UTC)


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
        "cik",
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


def test_companyfacts_payload_cik_must_match_the_requested_endpoint() -> None:
    mismatched = {**COMPANY_FACTS, "cik": 999999}

    def handler(request: httpx.Request) -> httpx.Response:
        payload = TICKERS if request.url.path.endswith("company_tickers.json") else mismatched
        return httpx.Response(200, json=payload, request=request)

    provider = SecFundamentalProvider(
        "Northstar research@example.com",
        transport=httpx.MockTransport(handler),
        sleeper=lambda _: None,
    )

    with pytest.raises(ProviderError) as captured:
        provider.fundamentals_with_evidence(
            ["AAPL"],
            DECISION,
            {"AAPL": 200.0},
            cik_by_ticker={"AAPL": 320193},
        )

    assert captured.value.category == "schema_changed"
    assert captured.value.retryable is False


def test_companyfacts_accepts_official_zero_padded_string_cik() -> None:
    string_cik_payload = {**COMPANY_FACTS, "cik": "0000320193"}

    def handler(request: httpx.Request) -> httpx.Response:
        payload = (
            TICKERS if request.url.path.endswith("company_tickers.json") else string_cik_payload
        )
        return httpx.Response(200, json=payload, request=request)

    provider = SecFundamentalProvider(
        "Northstar research@example.com",
        transport=httpx.MockTransport(handler),
        sleeper=lambda _: None,
    )

    bundle = provider.fundamentals_with_evidence(
        ["AAPL"],
        DECISION,
        {"AAPL": 200.0},
        cik_by_ticker={"AAPL": 320193},
    )

    assert [page.cik for page in bundle.pages] == [None, 320193]
    assert bundle.facts["cik"].unique().tolist() == [320193]


@pytest.mark.parametrize(
    "raw_cik",
    ["+320193", " 320193", "320193.0", "320193x", "0000000000", "000000320193"],
)
def test_companyfacts_rejects_noncanonical_string_cik(raw_cik: str) -> None:
    invalid_payload = {**COMPANY_FACTS, "cik": raw_cik}

    def handler(request: httpx.Request) -> httpx.Response:
        payload = TICKERS if request.url.path.endswith("company_tickers.json") else invalid_payload
        return httpx.Response(200, json=payload, request=request)

    provider = SecFundamentalProvider(
        "Northstar research@example.com",
        transport=httpx.MockTransport(handler),
        sleeper=lambda _: None,
    )

    with pytest.raises(ProviderError) as captured:
        provider.fundamentals_with_evidence(
            ["AAPL"],
            DECISION,
            {"AAPL": 200.0},
            cik_by_ticker={"AAPL": 320193},
        )

    assert captured.value.category == "schema_changed"
    assert captured.value.retryable is False


def test_historical_wikimedia_cik_fetches_companyfacts_for_ticker_absent_from_current_map() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        payload = {} if request.url.path.endswith("company_tickers.json") else COMPANY_FACTS
        return httpx.Response(200, json=payload, request=request)

    provider = SecFundamentalProvider(
        "Northstar research@example.com",
        transport=httpx.MockTransport(handler),
        sleeper=lambda _: None,
    )

    bundle = provider.fundamentals_with_evidence(
        ["HIST"],
        DECISION,
        {"HIST": 50.0},
        cik_by_ticker={"HIST": 320193},
    )

    assert bundle.fundamentals["ticker"].tolist() == ["HIST"]
    assert bundle.facts["ticker"].unique().tolist() == ["HIST"]
    assert len([request for request in requests if "companyfacts" in request.url.path]) == 1


def test_explicit_current_cik_authority_does_not_fall_back_to_live_ticker_map() -> None:
    requests: list[httpx.Request] = []
    payloads = {
        111: _company_facts_for_cik(111, accession="historical", filed="2025-05-01"),
        320193: COMPANY_FACTS,
    }

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("company_tickers.json"):
            return httpx.Response(200, json=TICKERS, request=request)
        cik = int(request.url.path.removesuffix(".json").rsplit("CIK", maxsplit=1)[1])
        return httpx.Response(200, json=payloads[cik], request=request)

    provider = SecFundamentalProvider(
        "Northstar research@example.com",
        transport=httpx.MockTransport(handler),
        sleeper=lambda _: None,
    )

    bundle = provider.fundamentals_with_evidence(
        ["AAPL"],
        DECISION,
        {},
        cik_by_ticker={},
        historical_ciks_by_ticker={"AAPL": (111,)},
    )

    assert [page.cik for page in bundle.pages] == [None, 111]
    assert bundle.facts["cik"].unique().tolist() == [111]
    assert bundle.fundamentals.empty


def test_historical_ciks_are_all_fetched_but_current_fundamentals_do_not_mix_entities() -> None:
    requests: list[httpx.Request] = []
    payloads = {
        111: _company_facts_for_cik(111, accession="predecessor", filed="2025-11-01"),
        222: _company_facts_for_cik(222, accession="current", filed="2025-05-01"),
    }

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("company_tickers.json"):
            return httpx.Response(200, json={}, request=request)
        cik = int(request.url.path.removesuffix(".json").rsplit("CIK", maxsplit=1)[1])
        return httpx.Response(200, json=payloads[cik], request=request)

    provider = SecFundamentalProvider(
        "Northstar research@example.com",
        transport=httpx.MockTransport(handler),
        sleeper=lambda _: None,
    )

    bundle = provider.fundamentals_with_evidence(
        ["MERGED"],
        DECISION,
        {"MERGED": 50.0},
        cik_by_ticker={"MERGED": 222},
        historical_ciks_by_ticker={"MERGED": (111, 222)},
    )

    assert [page.cik for page in bundle.pages] == [None, 111, 222]
    assert set(bundle.facts["cik"]) == {111, 222}
    assert set(bundle.facts["accession"]) == {"predecessor", "current"}
    assert bundle.fundamentals.loc[0, "ticker"] == "MERGED"
    assert bundle.fundamentals.loc[0, "available_at"] == datetime(2025, 5, 2, 4, tzinfo=UTC)
    assert len([request for request in requests if "companyfacts" in request.url.path]) == 2


def test_shared_historical_cik_is_fetched_once_and_attributed_to_each_ticker() -> None:
    requests: list[httpx.Request] = []
    payloads = {
        111: _company_facts_for_cik(111, accession="shared", filed="2025-03-01"),
        222: _company_facts_for_cik(222, accession="alpha-current", filed="2025-05-01"),
        333: _company_facts_for_cik(333, accession="beta-current", filed="2025-06-01"),
    }

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("company_tickers.json"):
            return httpx.Response(200, json={}, request=request)
        cik = int(request.url.path.removesuffix(".json").rsplit("CIK", maxsplit=1)[1])
        return httpx.Response(200, json=payloads[cik], request=request)

    provider = SecFundamentalProvider(
        "Northstar research@example.com",
        transport=httpx.MockTransport(handler),
        sleeper=lambda _: None,
    )

    bundle = provider.fundamentals_with_evidence(
        ["ALPHA", "BETA"],
        DECISION,
        {"ALPHA": 10.0, "BETA": 20.0},
        cik_by_ticker={"ALPHA": 222, "BETA": 333},
        historical_ciks_by_ticker={"ALPHA": (111, 222), "BETA": (111, 333)},
    )

    company_fact_requests = [request for request in requests if "companyfacts" in request.url.path]
    assert len(company_fact_requests) == 3
    assert [page.cik for page in bundle.pages] == [None, 111, 222, 333]
    shared = bundle.facts.loc[bundle.facts["cik"].eq(111)]
    assert shared[["ticker", "accession"]].to_records(index=False).tolist() == [
        ("ALPHA", "shared"),
        ("BETA", "shared"),
    ]
    assert bundle.fundamentals["ticker"].tolist() == ["ALPHA", "BETA"]
    assert bundle.fundamentals["available_at"].tolist() == [
        datetime(2025, 5, 2, 4, tzinfo=UTC),
        datetime(2025, 6, 2, 4, tzinfo=UTC),
    ]


def test_missing_historical_companyfacts_is_isolated_and_recorded() -> None:
    missing_cik = 1_132_979
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("company_tickers.json"):
            return httpx.Response(200, json=TICKERS, request=request)
        cik = int(request.url.path.removesuffix(".json").rsplit("CIK", maxsplit=1)[1])
        if cik == missing_cik:
            return httpx.Response(404, request=request)
        return httpx.Response(200, json=COMPANY_FACTS, request=request)

    provider = SecFundamentalProvider(
        "Northstar research@example.com",
        transport=httpx.MockTransport(handler),
        sleeper=lambda _: None,
        clock=lambda: DECISION,
    )

    bundle = provider.fundamentals_with_evidence(
        ["AAPL"],
        DECISION,
        {"AAPL": 200.0},
        cik_by_ticker={"AAPL": 320193},
        historical_ciks_by_ticker={"AAPL": (missing_cik, 320193)},
    )

    assert bundle.fundamentals["ticker"].tolist() == ["AAPL"]
    assert bundle.facts["cik"].unique().tolist() == [320193]
    assert [page.cik for page in bundle.pages] == [None, 320193]
    assert [(gap.cik, gap.tickers, gap.status_code, gap.received_at) for gap in bundle.gaps] == [
        (missing_cik, ("AAPL",), 404, DECISION)
    ]
    assert len([request for request in requests if "companyfacts" in request.url.path]) == 2


def test_missing_current_companyfacts_still_fails_closed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("company_tickers.json"):
            return httpx.Response(200, json=TICKERS, request=request)
        return httpx.Response(404, request=request)

    provider = SecFundamentalProvider(
        "Northstar research@example.com",
        transport=httpx.MockTransport(handler),
        sleeper=lambda _: None,
    )

    with pytest.raises(ProviderError) as captured:
        provider.fundamentals_with_evidence(
            ["AAPL"],
            DECISION,
            {"AAPL": 200.0},
            cik_by_ticker={"AAPL": 320193},
            historical_ciks_by_ticker={"AAPL": (320193,)},
        )

    assert captured.value.status_code == 404
    assert captured.value.retryable is False


@pytest.mark.parametrize("status", [403, 429, 500])
def test_non_404_historical_companyfacts_failure_is_never_suppressed(status: int) -> None:
    historical_cik = 1_132_979

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("company_tickers.json"):
            return httpx.Response(200, json=TICKERS, request=request)
        cik = int(request.url.path.removesuffix(".json").rsplit("CIK", maxsplit=1)[1])
        if cik == historical_cik:
            return httpx.Response(status, request=request)
        return httpx.Response(200, json=COMPANY_FACTS, request=request)

    provider = SecFundamentalProvider(
        "Northstar research@example.com",
        transport=httpx.MockTransport(handler),
        sleeper=lambda _: None,
    )

    with pytest.raises(ProviderError) as captured:
        provider.fundamentals_with_evidence(
            ["AAPL"],
            DECISION,
            {"AAPL": 200.0},
            cik_by_ticker={"AAPL": 320193},
            historical_ciks_by_ticker={"AAPL": (historical_cik, 320193)},
        )

    assert captured.value.status_code == status


@pytest.mark.parametrize(
    "historical_ciks",
    [
        {"AAPL": [320193]},
        {"AAPL": ()},
        {"AAPL": (320193, 320193)},
        {"AAPL": (True,)},
    ],
)
def test_historical_cik_mapping_is_strictly_validated(
    historical_ciks: object,
) -> None:
    provider = SecFundamentalProvider(
        "Northstar research@example.com",
        transport=httpx.MockTransport(lambda request: httpx.Response(500, request=request)),
        sleeper=lambda _: None,
    )

    with pytest.raises(ValueError, match="historical ticker identity"):
        provider.fundamentals_with_evidence(
            ["AAPL"],
            DECISION,
            {"AAPL": 200.0},
            cik_by_ticker={"AAPL": 320193},
            historical_ciks_by_ticker=historical_ciks,  # type: ignore[arg-type]
        )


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


def test_companyfacts_mapping_discards_tags_outside_supported_fixed_factors() -> None:
    payload = {
        **COMPANY_FACTS,
        "facts": {
            "us-gaap": {
                "NetIncomeLoss": _single_fact_definition("NetIncomeLoss"),
                "UnrelatedDisclosureTag": _single_fact_definition("UnrelatedDisclosureTag"),
            }
        },
    }

    facts = SecFundamentalProvider.map_company_facts("AAPL", payload)

    assert {fact.tag for fact in facts} == {"NetIncomeLoss"}


def test_companyfacts_mapping_preserves_every_supported_fundamental_and_factor_alias() -> None:
    payload = {
        **COMPANY_FACTS,
        "facts": {
            "us-gaap": {
                tag: _single_fact_definition(tag)
                for tag in REQUIRED_FACT_TAGS
                if tag != "EntityCommonStockSharesOutstanding"
            },
            "dei": {
                "EntityCommonStockSharesOutstanding": _single_fact_definition(
                    "EntityCommonStockSharesOutstanding"
                )
            },
        },
    }

    facts = SecFundamentalProvider.map_company_facts("AAPL", payload)

    assert {fact.tag for fact in facts} == REQUIRED_FACT_TAGS


def test_companyfacts_mapping_requires_the_official_taxonomy_for_each_supported_tag() -> None:
    payload = {
        **COMPANY_FACTS,
        "facts": {
            "us-gaap": {
                "NetIncomeLoss": _single_fact_definition("NetIncomeLoss"),
                "EntityCommonStockSharesOutstanding": _single_fact_definition(
                    "EntityCommonStockSharesOutstanding"
                ),
            },
            "dei": {
                "EntityCommonStockSharesOutstanding": _single_fact_definition(
                    "EntityCommonStockSharesOutstanding"
                ),
                "NetIncomeLoss": _single_fact_definition("NetIncomeLoss"),
            },
        },
    }

    facts = SecFundamentalProvider.map_company_facts("AAPL", payload)

    assert {(fact.taxonomy, fact.tag) for fact in facts} == {
        ("us-gaap", "NetIncomeLoss"),
        ("dei", "EntityCommonStockSharesOutstanding"),
    }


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
