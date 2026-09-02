from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from us_stock_quant.infrastructure.alpaca_corporate_actions_provider import (
    AlpacaCorporateActionsProvider,
)
from us_stock_quant.infrastructure.alpaca_sip_provider import EvidenceProviderError

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "evidence"
NOW = datetime(2024, 6, 12, 12, tzinfo=UTC)


def test_alpaca_actions_use_header_credentials_and_preserve_public_fields() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200, content=(FIXTURES / "alpaca_corporate_actions.json").read_bytes()
        )

    provider = AlpacaCorporateActionsProvider(
        SecretStr("test-key"),
        SecretStr("test-secret"),
        transport=httpx.MockTransport(handler),
        clock=lambda: NOW,
    )
    captured = provider.fetch(
        symbols=("NVDA", "AAPL"), start=date(2024, 5, 1), end=date(2024, 6, 30)
    )

    assert [item.provider_event_id for item in captured.items] == [
        "alpaca-dividend-1",
        "alpaca-split-1",
    ]
    split = next(item for item in captured.items if item.action_type == "split")
    assert str(split.ratio) == "1E+1"
    dividend = next(item for item in captured.items if item.action_type == "dividend")
    assert (str(dividend.cash), dividend.currency) == ("0.25", "USD")
    assert dividend.record_date == date(2024, 5, 13)
    assert dividend.payable_date == date(2024, 5, 16)
    request = requests[0]
    assert request.url.host == "data.alpaca.markets"
    assert request.url.params["symbols"] == "AAPL,NVDA"
    assert request.url.params["start"] == "2024-05-01"
    assert request.url.params["end"] == "2024-06-30"
    assert request.url.params["types"] == "forward_split,reverse_split,cash_dividend"
    assert request.url.params["region"] == "us"
    assert request.url.params["data_quality"] == "complete"
    assert request.headers["APCA-API-KEY-ID"] == "test-key"
    assert "test-key" not in str(request.url)


def test_alpaca_actions_translate_class_share_symbol_at_provider_boundary() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={"corporate_actions": {}, "next_page_token": None},
        )

    captured = AlpacaCorporateActionsProvider(
        SecretStr("test-key"),
        SecretStr("test-secret"),
        transport=httpx.MockTransport(handler),
        clock=lambda: NOW,
    ).fetch(symbols=("BF-B",), start=date(2024, 1, 1), end=date(2024, 2, 1))

    assert requests[0].url.params["symbols"] == "BF.B"
    assert captured.request.symbols == ("BF-B",)


def test_alpaca_actions_batch_large_symbol_universe() -> None:
    symbols = tuple(f"X{index:03d}" for index in range(101))
    batches: list[tuple[str, ...]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        batches.append(tuple(request.url.params["symbols"].split(",")))
        return httpx.Response(
            200,
            json={"corporate_actions": {}, "next_page_token": None},
        )

    captured = AlpacaCorporateActionsProvider(
        SecretStr("test-key"),
        SecretStr("test-secret"),
        transport=httpx.MockTransport(handler),
        clock=lambda: NOW,
    ).fetch(symbols=symbols, start=date(2024, 1, 1), end=date(2024, 2, 1))

    assert tuple(len(batch) for batch in batches) == (100, 1)
    assert tuple(page.sequence for page in captured.pages) == (1, 2)


def test_alpaca_actions_preserve_missing_optional_dividend_dates() -> None:
    provider = AlpacaCorporateActionsProvider(
        SecretStr("test-key"),
        SecretStr("test-secret"),
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(
                200,
                json={
                    "corporate_actions": {
                        "cash_dividends": [
                            {
                                "id": "dividend-without-settlement-dates",
                                "symbol": "AAPL",
                                "cusip": "037833100",
                                "process_date": "2024-05-01",
                                "ex_date": "2024-05-10",
                                "rate": "0.25",
                                "foreign": False,
                                "special": False,
                            }
                        ]
                    },
                    "next_page_token": None,
                },
            )
        ),
        clock=lambda: NOW,
    )

    captured = provider.fetch(symbols=("AAPL",), start=date(2024, 5, 1), end=date(2024, 5, 31))

    assert len(captured.items) == 1
    assert captured.items[0].record_date is None
    assert captured.items[0].payable_date is None


def test_alpaca_actions_preserve_unknown_foreign_dividend_currency() -> None:
    provider = AlpacaCorporateActionsProvider(
        SecretStr("test-key"),
        SecretStr("test-secret"),
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(
                200,
                json={
                    "corporate_actions": {
                        "cash_dividends": [
                            {
                                "id": "foreign-dividend-without-currency",
                                "symbol": "ACN",
                                "cusip": "G1151C101",
                                "process_date": "2024-05-01",
                                "ex_date": "2024-05-10",
                                "record_date": "2024-05-13",
                                "payable_date": "2024-05-16",
                                "rate": "0.25",
                                "foreign": True,
                                "special": False,
                            }
                        ]
                    },
                    "next_page_token": None,
                },
            )
        ),
        clock=lambda: NOW,
    )

    captured = provider.fetch(symbols=("ACN",), start=date(2024, 5, 1), end=date(2024, 5, 31))

    assert captured.items[0].currency is None


def test_alpaca_actions_preserve_split_with_unknown_settlement_dates() -> None:
    provider = AlpacaCorporateActionsProvider(
        SecretStr("test-key"),
        SecretStr("test-secret"),
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(
                200,
                json={
                    "corporate_actions": {
                        "forward_splits": [
                            {
                                "id": "split-without-settlement-dates",
                                "symbol": "HON",
                                "cusip": "438516106",
                                "process_date": "2024-05-01",
                                "ex_date": "2024-05-10",
                                "old_rate": "1",
                                "new_rate": "3",
                            }
                        ]
                    },
                    "next_page_token": None,
                },
            )
        ),
        clock=lambda: NOW,
    )

    captured = provider.fetch(symbols=("HON",), start=date(2024, 5, 1), end=date(2024, 5, 31))

    assert captured.items[0].record_date is None
    assert captured.items[0].payable_date is None
    assert str(captured.items[0].ratio) == "3"


def test_alpaca_actions_accept_historical_official_field_variants() -> None:
    provider = AlpacaCorporateActionsProvider(
        SecretStr("test-key"),
        SecretStr("test-secret"),
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(
                200,
                json={
                    "corporate_actions": {
                        "cash_dividends": [
                            {
                                "id": "dividend-with-due-bill-window",
                                "symbol": "AIV",
                                "cusip": "03748R747",
                                "process_date": "2024-05-01",
                                "ex_date": "2024-05-10",
                                "record_date": "2024-05-13",
                                "payable_date": "2024-05-16",
                                "due_bill_on_date": "2024-05-09",
                                "due_bill_off_date": "2024-05-10",
                                "rate": "0.25",
                                "foreign": False,
                                "special": False,
                            }
                        ],
                        "reverse_splits": [
                            {
                                "id": "split-with-old-and-new-cusips",
                                "symbol": "AIV",
                                "old_cusip": "03748R101",
                                "new_cusip": "03748R747",
                                "process_date": "2024-05-01",
                                "ex_date": "2024-05-10",
                                "old_rate": "10",
                                "new_rate": "1",
                            }
                        ],
                    },
                    "next_page_token": None,
                },
            )
        ),
        clock=lambda: NOW,
    )

    captured = provider.fetch(symbols=("AIV",), start=date(2024, 5, 1), end=date(2024, 5, 31))

    assert len(captured.items) == 2
    split = next(item for item in captured.items if item.action_type == "split")
    assert str(split.ratio) == "0.1"


@pytest.mark.parametrize(
    "status,code",
    [
        (401, "evidence_authentication_failed"),
        (403, "evidence_entitlement_unavailable"),
        (429, "evidence_rate_limited"),
        (503, "evidence_provider_unavailable"),
    ],
)
def test_alpaca_actions_map_safe_provider_errors(status: int, code: str) -> None:
    provider = AlpacaCorporateActionsProvider(
        SecretStr("private-key"),
        SecretStr("private-secret"),
        transport=httpx.MockTransport(lambda _request: httpx.Response(status)),
        clock=lambda: NOW,
    )
    with pytest.raises(EvidenceProviderError) as captured:
        provider.fetch(symbols=("AAPL",), start=date(2024, 1, 1), end=date(2024, 2, 1))
    assert captured.value.code == code
    assert "private" not in str(captured.value)


@pytest.mark.parametrize(
    "mutation",
    [
        lambda item: item.update({"symbol": "MSFT"}),
        lambda item: item.update({"process_date": None}),
        lambda item: item.update({"new_rate": True}),
        lambda item: item.update({"extra": "unexpected"}),
        lambda item: item.update({"ex_date": "not-a-date"}),
    ],
)
def test_alpaca_actions_reject_non_authoritative_rows(mutation) -> None:  # type: ignore[no-untyped-def]
    payload = json.loads((FIXTURES / "alpaca_corporate_actions.json").read_text())
    mutation(payload["corporate_actions"]["forward_splits"][0])
    provider = AlpacaCorporateActionsProvider(
        SecretStr("test-key"),
        SecretStr("test-secret"),
        transport=httpx.MockTransport(lambda _request: httpx.Response(200, json=payload)),
        clock=lambda: NOW,
    )
    with pytest.raises(EvidenceProviderError, match="could not be completed") as captured:
        provider.fetch(symbols=("NVDA", "AAPL"), start=date(2024, 5, 1), end=date(2024, 6, 30))
    assert captured.value.provider == "alpaca_corporate_actions"
    assert captured.value.dataset == "us_equity_corporate_actions"


def test_alpaca_actions_preserve_exact_source_for_network_failures() -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline", request=request)

    provider = AlpacaCorporateActionsProvider(
        SecretStr("test-key"),
        SecretStr("test-secret"),
        transport=httpx.MockTransport(fail),
        clock=lambda: NOW,
    )

    with pytest.raises(EvidenceProviderError) as captured:
        provider.fetch(symbols=("AAPL",), start=date(2024, 1, 1), end=date(2024, 2, 1))

    assert captured.value.code == "evidence_provider_unavailable"
    assert captured.value.provider == "alpaca_corporate_actions"
    assert captured.value.dataset == "us_equity_corporate_actions"
