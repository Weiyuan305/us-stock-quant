from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from traceback import format_exception
from typing import cast

import pytest
from pydantic import SecretStr

from us_stock_quant.domain.news import (
    NewsFetchRequest,
    NewsProviderState,
    NewsUniverseIdentity,
)
from us_stock_quant.infrastructure.finnhub_news_provider import FinnhubNewsProvider
from us_stock_quant.infrastructure.news_provider_base import NEWS_PROVIDER_CAPABILITIES
from us_stock_quant.infrastructure.provider_errors import ProviderError

FIXTURES = Path(__file__).parents[1] / "fixtures" / "news"
NOW = datetime(2026, 8, 8, 12, tzinfo=UTC)
HOSTILE_SENTINEL = "hostile-root-row-secret-sentinel"


class _HostileMapping(Mapping[str, object]):
    def __getitem__(self, key: str) -> object:
        del key
        raise RuntimeError(HOSTILE_SENTINEL)

    def __iter__(self) -> Iterator[str]:
        raise RuntimeError(HOSTILE_SENTINEL)

    def __len__(self) -> int:
        raise RuntimeError(HOSTILE_SENTINEL)

    def __deepcopy__(self, memo: object) -> _HostileMapping:
        del memo
        return self


class _HostileList(list[object]):
    def __iter__(self) -> Iterator[object]:
        raise RuntimeError(HOSTILE_SENTINEL)

    def __deepcopy__(self, memo: object) -> _HostileList:
        del memo
        return self


def _fixture() -> object:
    return json.loads((FIXTURES / "finnhub_company_news.json").read_text())


def _universe(size: int = 35) -> tuple[NewsUniverseIdentity, ...]:
    priority = (
        NewsUniverseIdentity("aapl", "Apple", rank=1, is_holding=True),
        NewsUniverseIdentity("NVDA", "Nvidia", rank=2, is_holding=True),
        NewsUniverseIdentity("MSFT", "Microsoft", rank=3, is_top30=True),
        NewsUniverseIdentity("AAPL", "Apple duplicate", rank=1, is_holding=True),
    )
    remainder = tuple(
        NewsUniverseIdentity(f"T{index:03d}", f"Company {index}", rank=index + 10)
        for index in range(max(0, size - 3))
    )
    return (*priority, *remainder)


def _request(
    *,
    universe: tuple[NewsUniverseIdentity, ...] | None = None,
    cursor: str | None = None,
    scope: str = "all",
) -> NewsFetchRequest:
    return NewsFetchRequest(
        since=datetime(2026, 8, 1, 3, tzinfo=UTC),
        until=datetime(2026, 8, 8, 4, tzinfo=UTC),
        universe=_universe() if universe is None else universe,
        cursor=cursor,
        limit=100,
        scope=scope,
    )


class _JsonClient:
    def __init__(self, *results: object, default: object | None = None) -> None:
        self.results = list(results)
        self.default = [] if default is None else default
        self.calls: list[tuple[str, dict[str, object], dict[str, str]]] = []

    def get_json(
        self,
        url: str,
        *,
        params: Mapping[str, object] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> object:
        self.calls.append((url, dict(params or {}), dict(headers or {})))
        result = self.results.pop(0) if self.results else deepcopy(self.default)
        if isinstance(result, BaseException):
            raise result
        return deepcopy(result)


def _provider(client: _JsonClient) -> FinnhubNewsProvider:
    return FinnhubNewsProvider(SecretStr("finnhub-test-secret"), client=client, clock=lambda: NOW)


def test_finnhub_selects_priority_symbols_then_rotating_group_with_exact_params() -> None:
    client = _JsonClient(_fixture())
    provider = _provider(client)

    page = provider.fetch(_request(scope="group:2"))

    requested = [call[1]["symbol"] for call in client.calls]
    assert requested[:3] == ["AAPL", "NVDA", "MSFT"]
    assert len(requested) == 20
    assert len(set(requested)) == 20
    assert page.request_count == 20
    assert page.covered_symbols == tuple(requested)
    assert page.next_cursor == "group:3"
    assert page.exhausted is False
    assert client.calls[0] == (
        "https://finnhub.io/api/v1/company-news",
        {
            "symbol": "AAPL",
            "from": "2026-08-01",
            "to": "2026-08-08",
            "token": "finnhub-test-secret",
        },
        {},
    )
    assert provider.name == "finnhub"
    assert provider.capabilities == NEWS_PROVIDER_CAPABILITIES["finnhub"]


def test_finnhub_cursor_rotates_remainder_and_empty_success_advances() -> None:
    first_client = _JsonClient(default=[])
    second_client = _JsonClient(default=[])

    first = _provider(first_client).fetch(_request(cursor="group:0"))
    second = _provider(second_client).fetch(_request(cursor="group:1"))

    first_symbols = [call[1]["symbol"] for call in first_client.calls]
    second_symbols = [call[1]["symbol"] for call in second_client.calls]
    assert first_symbols[:3] == second_symbols[:3] == ["AAPL", "NVDA", "MSFT"]
    assert set(first_symbols[3:]).isdisjoint(second_symbols[3:])
    assert first.next_cursor == "group:1"
    assert second.next_cursor == "group:2"
    assert first.covered_symbols == tuple(first_symbols)
    assert second.covered_symbols == tuple(second_symbols)
    assert first.items == second.items == ()


@pytest.mark.parametrize("cursor", ["group:-1", "group:1x", "batch:1"])
def test_finnhub_rejects_invalid_cursor_before_requests(cursor: str) -> None:
    client = _JsonClient(default=[])

    with pytest.raises(ValueError, match="^invalid Finnhub news cursor$"):
        _provider(client).fetch(_request(cursor=cursor))

    assert client.calls == []


def test_finnhub_maps_safe_fields_quarantines_bad_sibling_and_deduplicates_ids() -> None:
    payload = _fixture()
    assert isinstance(payload, list)
    payload.append(deepcopy(payload[0]))
    client = _JsonClient(payload, default=[])

    page = _provider(client).fetch(_request(universe=_universe(3)))

    assert len(page.items) == 1
    item = page.items[0]
    assert item.provider_item_id == "101"
    assert item.source_name == "Reuters"
    assert item.symbols == ("AAPL",)
    assert item.url == "https://news.example.test/apple-services"
    assert dict(item.metadata) == {"category": "company", "related": "AAPL"}
    assert len(item.excerpt or "") <= 600
    assert [entry.provider_item_id for entry in page.rejected] == ["bad-102"]
    rendered = repr(page)
    for forbidden in ("private-101", "unknown_body", "must not be retained"):
        assert forbidden not in rendered


def test_finnhub_quarantines_generic_api_url_instead_of_clustering_distinct_articles() -> None:
    payload = _fixture()
    assert isinstance(payload, list)
    first = payload[0]
    second = deepcopy(first)
    first["id"] = 101
    first["headline"] = "First unrelated company story"
    first["url"] = "https://finnhub.io/api/news"
    second["id"] = 102
    second["headline"] = "Second unrelated market story"
    second["url"] = "https://finnhub.io/api/v1/company-news"
    payload[:] = [first, second]

    page = _provider(_JsonClient(payload, default=[])).fetch(
        _request(universe=(NewsUniverseIdentity("AAPL", "Apple"),))
    )

    assert page.items == ()
    assert [entry.provider_item_id for entry in page.rejected] == ["101", "102"]
    assert all(
        dict(entry.safe_fields) == {"provider_item_id": entry.provider_item_id}
        for entry in page.rejected
    )


def test_finnhub_quarantines_percent_encoded_userinfo_and_unsafe_vendor_id() -> None:
    payload = _fixture()
    assert isinstance(payload, list)
    row = payload[0]
    row["id"] = "https://vendor.test/item?token=private-id"
    row["url"] = "https://user%40example.test:pass%2Fvalue@news.example.test/item"
    payload[:] = [row]

    page = _provider(_JsonClient(payload, default=[])).fetch(
        _request(universe=(NewsUniverseIdentity("AAPL", "Apple"),))
    )

    assert page.items == ()
    assert page.rejected[0].provider_item_id is None
    assert dict(page.rejected[0].safe_fields) == {}
    rendered = repr(page)
    assert "private-id" not in rendered
    assert "pass%2Fvalue" not in rendered


def test_finnhub_quarantine_omits_bearer_like_vendor_id() -> None:
    payload = _fixture()
    assert isinstance(payload, list)
    payload[0]["id"] = "Bearer private-id"
    payload[:] = [payload[0]]

    page = _provider(_JsonClient(payload)).fetch(
        _request(universe=(NewsUniverseIdentity("AAPL", "Apple"),))
    )

    assert page.items == ()
    assert page.rejected[0].provider_item_id is None
    assert "private-id" not in repr(page)


@pytest.mark.parametrize("payload", [_HostileMapping(), _HostileList()])
def test_finnhub_contains_hostile_root_as_fixed_schema_error_and_honest_probe(
    payload: object,
) -> None:
    request = _request(universe=(NewsUniverseIdentity("AAPL", "Apple"),))
    fetch_client = _JsonClient(payload)

    with pytest.raises(ProviderError) as captured:
        _provider(fetch_client).fetch(request)

    rendered = "".join(
        (
            str(captured.value),
            repr(captured.value),
            "".join(format_exception(captured.value)),
        )
    )
    assert str(captured.value) == "Finnhub News returned an invalid response."
    assert captured.value.category == "schema_changed"
    assert captured.value.retryable is False
    assert captured.value.__cause__ is None
    assert captured.value.__context__ is None
    assert HOSTILE_SENTINEL not in rendered

    probe_client = _JsonClient(payload)
    probe = _provider(probe_client).probe()
    assert len(probe_client.calls) == 1
    assert probe.state is NewsProviderState.UNAVAILABLE
    assert probe.message == "Finnhub News returned an invalid response."


def test_finnhub_quarantines_hostile_mapping_row_and_keeps_valid_sibling() -> None:
    payload = _fixture()
    assert isinstance(payload, list)
    payload[:] = [payload[0], _HostileMapping()]

    page = _provider(_JsonClient(payload)).fetch(
        _request(universe=(NewsUniverseIdentity("AAPL", "Apple"),))
    )

    assert [item.provider_item_id for item in page.items] == ["101"]
    assert len(page.rejected) == 1
    assert page.rejected[0].provider_item_id is None
    assert dict(page.rejected[0].safe_fields) == {}
    assert HOSTILE_SENTINEL not in repr(page)


@pytest.mark.parametrize("payload", [{}, {"data": []}, "[]", None])
def test_finnhub_rejects_invalid_root_schema(payload: object) -> None:
    with pytest.raises(ProviderError) as captured:
        _provider(_JsonClient(payload)).fetch(
            _request(universe=(NewsUniverseIdentity("AAPL", "Apple"),))
        )

    assert str(captured.value) == "Finnhub News returned an invalid response."
    assert captured.value.category == "schema_changed"
    assert captured.value.retryable is False
    assert captured.value.__cause__ is None
    assert captured.value.__context__ is None


def test_finnhub_empty_universe_is_zero_call_and_exhausted() -> None:
    client = _JsonClient(default=[])

    page = _provider(client).fetch(_request(universe=()))

    assert client.calls == []
    assert page.request_count == 0
    assert page.next_cursor is None
    assert page.exhausted is True


def test_finnhub_requires_nonblank_secretstr_at_construction() -> None:
    client = _JsonClient(default=[])

    for credential in (None, SecretStr(""), SecretStr("   "), "plain-text"):
        with pytest.raises(ValueError, match="^Finnhub API key must be a nonblank SecretStr$"):
            FinnhubNewsProvider(cast(SecretStr | None, credential), client=client)

    assert client.calls == []


@pytest.mark.parametrize(
    ("failure", "state", "message"),
    [
        (
            ProviderError("raw auth", category="authentication", retryable=False, status_code=401),
            NewsProviderState.UNAVAILABLE,
            "Finnhub News authentication failed.",
        ),
        (
            ProviderError(
                "raw forbidden", category="unavailable", retryable=False, status_code=403
            ),
            NewsProviderState.UNAVAILABLE,
            "Finnhub News access is unavailable.",
        ),
        (
            ProviderError("raw throttle", category="rate_limited", retryable=True, status_code=429),
            NewsProviderState.DEGRADED,
            "Finnhub News is temporarily unavailable.",
        ),
        (
            ProviderError("raw schema", category="schema_changed", retryable=False),
            NewsProviderState.UNAVAILABLE,
            "Finnhub News returned an invalid response.",
        ),
    ],
)
def test_finnhub_probe_is_one_call_and_maps_honest_safe_states(
    failure: ProviderError,
    state: NewsProviderState,
    message: str,
) -> None:
    client = _JsonClient(failure)

    probe = _provider(client).probe()

    assert len(client.calls) == 1
    assert probe.configured is True
    assert probe.state is state
    assert probe.message == message


def test_finnhub_empty_probe_is_healthy_and_repr_errors_are_secret_safe() -> None:
    healthy_client = _JsonClient([])
    healthy = _provider(healthy_client)

    probe = healthy.probe()

    assert probe.state is NewsProviderState.HEALTHY
    assert probe.message is None
    assert len(healthy_client.calls) == 1
    assert repr(healthy) == "FinnhubNewsProvider(configured=True)"

    failure = ProviderError(
        "authorization: bearer private-upstream-detail",
        category="unavailable",
        retryable=True,
    )
    broken = _provider(_JsonClient(failure))
    with pytest.raises(ProviderError) as captured:
        broken.fetch(_request(universe=(NewsUniverseIdentity("AAPL", "Apple"),)))
    rendered = "".join(
        (
            repr(broken),
            str(captured.value),
            repr(captured.value),
            "".join(format_exception(captured.value)),
        )
    )
    assert str(captured.value) == "Finnhub News request failed."
    assert captured.value.__cause__ is None
    assert captured.value.__context__ is None
    for forbidden in ("finnhub-test-secret", "private-upstream-detail"):
        assert forbidden not in rendered
