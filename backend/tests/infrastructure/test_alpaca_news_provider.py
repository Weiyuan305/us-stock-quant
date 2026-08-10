from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from traceback import format_exception

import pytest
from pydantic import SecretStr

from us_stock_quant.domain.news import (
    NewsFetchRequest,
    NewsProviderState,
    NewsUniverseIdentity,
)
from us_stock_quant.infrastructure.alpaca_news_provider import AlpacaNewsProvider
from us_stock_quant.infrastructure.news_provider_base import NEWS_PROVIDER_CAPABILITIES
from us_stock_quant.infrastructure.provider_errors import ProviderError

FIXTURES = Path(__file__).parents[1] / "fixtures" / "news"
NOW = datetime(2026, 8, 8, 12, tzinfo=UTC)


def _fixture(name: str) -> object:
    return json.loads((FIXTURES / name).read_text())


def _request(*, cursor: str | None = None, limit: int = 75) -> NewsFetchRequest:
    return NewsFetchRequest(
        since=datetime(2026, 8, 1, tzinfo=UTC),
        until=datetime(2026, 8, 8, tzinfo=UTC),
        universe=(
            NewsUniverseIdentity("aapl", "Apple", cik="320193"),
            NewsUniverseIdentity("MSFT", "Microsoft", cik="789019"),
            NewsUniverseIdentity("AAPL", "Apple duplicate", cik="320193"),
        ),
        cursor=cursor,
        limit=limit,
        scope="top30",
    )


class _JsonClient:
    def __init__(self, *results: object) -> None:
        self.results = list(results)
        self.calls: list[tuple[str, Mapping[str, object], Mapping[str, str]]] = []
        self.closed = False

    def get_json(
        self,
        url: str,
        *,
        params: Mapping[str, object] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> object:
        self.calls.append((url, dict(params or {}), dict(headers or {})))
        result = self.results.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result

    def close(self) -> None:
        self.closed = True


def _credentials() -> tuple[SecretStr, SecretStr]:
    return SecretStr("test-key-value"), SecretStr("test-secret-value")


def test_alpaca_maps_entitlement_pagination_and_quarantine() -> None:
    client = _JsonClient(_fixture("alpaca_page.json"))
    key, secret = _credentials()
    provider = AlpacaNewsProvider(key, secret, client=client, clock=lambda: NOW)

    page = provider.fetch(_request(cursor="previous-page"))

    assert provider.name == "alpaca"
    assert provider.capabilities == NEWS_PROVIDER_CAPABILITIES["alpaca"]
    assert provider.stream_url == "wss://stream.data.alpaca.markets/v1beta1/news"
    assert page.request_count == 1
    assert page.covered_symbols == ("AAPL", "MSFT")
    assert page.next_cursor == "next-page-token"
    assert page.exhausted is False
    assert len(page.items) == 1
    item = page.items[0]
    assert item.provider_item_id == "39012894"
    assert item.symbols == ("AAPL", "MSFT")
    assert dict(item.metadata) == {"author": "Reuters", "images": 0}
    assert "content" not in item.metadata
    assert item.excerpt == "Two technology companies announced a new cloud partnership."
    assert [(entry.provider_item_id, dict(entry.safe_fields)) for entry in page.rejected] == [
        ("39012895", {"provider_item_id": "39012895"})
    ]
    url, params, headers = client.calls[0]
    assert url == "https://data.alpaca.markets/v1beta1/news"
    assert params == {
        "start": "2026-08-01T00:00:00+00:00",
        "end": "2026-08-08T00:00:00+00:00",
        "symbols": "AAPL,MSFT",
        "limit": 50,
        "sort": "asc",
        "page_token": "previous-page",
    }
    assert headers == {
        "APCA-API-KEY-ID": key.get_secret_value(),
        "APCA-API-SECRET-KEY": secret.get_secret_value(),
        "Accept": "application/json",
    }
    assert client.closed is False


def test_alpaca_caps_summary_and_discards_body_and_image_values() -> None:
    payload = _fixture("alpaca_page.json")
    assert isinstance(payload, dict)
    row = payload["news"][0]
    row["summary"] = "x" * 700
    row["content"] = "article body must not be retained"
    row["images"] = [
        {"url": "https://images.example.test/private-image", "size": "large"},
        "not-even-a-mapping",
    ]
    row["source"] = "   "
    payload["news"] = [row]
    payload["next_page_token"] = None
    key, secret = _credentials()

    page = AlpacaNewsProvider(key, secret, client=_JsonClient(payload), clock=lambda: NOW).fetch(
        _request(limit=2)
    )

    item = page.items[0]
    assert item.excerpt == "x" * 600
    assert item.source_name == "Alpaca"
    assert dict(item.metadata) == {"author": "Reuters", "images": 2}
    assert "content" not in repr(item)
    assert "private-image" not in repr(item)
    assert page.next_cursor is None
    assert page.exhausted is True


@pytest.mark.parametrize("root", [[], {}, {"news": {}}, {"news": [], "next_page_token": 7}])
def test_alpaca_rejects_malformed_page_schema(root: object) -> None:
    key, secret = _credentials()
    provider = AlpacaNewsProvider(key, secret, client=_JsonClient(root), clock=lambda: NOW)

    with pytest.raises(ProviderError) as captured:
        provider.fetch(_request())

    assert captured.value.category == "schema_changed"
    assert captured.value.retryable is False


def test_alpaca_missing_configuration_is_zero_call_and_safe() -> None:
    client = _JsonClient({"news": []})
    provider = AlpacaNewsProvider(None, SecretStr(""), client=client, clock=lambda: NOW)

    assert repr(provider) == "AlpacaNewsProvider(configured=False)"
    probe = provider.probe()
    assert probe.configured is False
    assert probe.state is NewsProviderState.UNCONFIGURED
    assert probe.capabilities == NEWS_PROVIDER_CAPABILITIES["alpaca"]
    with pytest.raises(ProviderError) as captured:
        provider.fetch(_request())
    assert captured.value.category == "authentication"
    assert captured.value.retryable is False
    assert client.calls == []


@pytest.mark.parametrize(
    ("status", "expected_state", "message"),
    [
        (401, NewsProviderState.UNAVAILABLE, "Alpaca News authentication failed."),
        (
            403,
            NewsProviderState.UNAVAILABLE,
            "Alpaca credentials do not include News access.",
        ),
        (429, NewsProviderState.DEGRADED, "Alpaca News is temporarily unavailable."),
        (503, NewsProviderState.DEGRADED, "Alpaca News is temporarily unavailable."),
        (400, NewsProviderState.UNAVAILABLE, "Alpaca News returned an invalid response."),
    ],
)
def test_alpaca_probe_maps_safe_states(
    status: int,
    expected_state: NewsProviderState,
    message: str,
) -> None:
    failure = ProviderError(
        "fixed client failure",
        category="invalid_response",
        retryable=status in {429, 503},
        status_code=status,
    )
    client = _JsonClient(failure)
    key, secret = _credentials()

    probe = AlpacaNewsProvider(key, secret, client=client, clock=lambda: NOW).probe()

    assert probe.configured is True
    assert probe.state is expected_state
    assert probe.message == message
    _, params, _ = client.calls[0]
    assert params == {
        "start": "2026-08-01T12:00:00+00:00",
        "end": "2026-08-08T12:00:00+00:00",
        "limit": 1,
        "sort": "asc",
    }


@pytest.mark.parametrize("payload", [{"news": []}, {"news": [], "next_page_token": None}])
def test_alpaca_valid_empty_probe_is_healthy(payload: object) -> None:
    key, secret = _credentials()

    probe = AlpacaNewsProvider(key, secret, client=_JsonClient(payload), clock=lambda: NOW).probe()

    assert probe.state is NewsProviderState.HEALTHY
    assert probe.message is None


def test_alpaca_repr_and_errors_never_render_credentials_or_raw_client_details() -> None:
    key, secret = _credentials()
    failure = ProviderError(
        "authorization: bearer private upstream detail",
        category="unavailable",
        retryable=True,
    )
    provider = AlpacaNewsProvider(key, secret, client=_JsonClient(failure), clock=lambda: NOW)

    with pytest.raises(ProviderError) as captured:
        provider.fetch(_request())

    rendered = "".join(
        (
            repr(provider),
            str(captured.value),
            repr(captured.value),
            "".join(format_exception(captured.value)),
        )
    )
    assert repr(provider) == "AlpacaNewsProvider(configured=True)"
    assert captured.value.category == "unavailable"
    assert captured.value.retryable is True
    assert captured.value.__cause__ is None
    assert captured.value.__context__ is None
    for forbidden in (
        key.get_secret_value(),
        secret.get_secret_value(),
        "private upstream detail",
    ):
        assert forbidden not in rendered


def test_alpaca_quarantine_omits_sensitive_or_query_bearing_vendor_ids() -> None:
    payload = _fixture("alpaca_page.json")
    assert isinstance(payload, dict)
    row = payload["news"][1]
    row["id"] = "https://vendor.example/item?token=private-value"
    payload["news"] = [row]
    key, secret = _credentials()

    page = AlpacaNewsProvider(key, secret, client=_JsonClient(payload), clock=lambda: NOW).fetch(
        _request()
    )

    assert page.rejected[0].provider_item_id is None
    assert dict(page.rejected[0].safe_fields) == {}
    assert "private-value" not in repr(page.rejected)


def test_alpaca_probe_treats_5xx_as_degraded_even_if_client_marks_nonretryable() -> None:
    key, secret = _credentials()
    failure = ProviderError(
        "fixed failure",
        category="invalid_response",
        retryable=False,
        status_code=500,
    )

    probe = AlpacaNewsProvider(key, secret, client=_JsonClient(failure), clock=lambda: NOW).probe()

    assert probe.state is NewsProviderState.DEGRADED
    assert probe.message == "Alpaca News is temporarily unavailable."


def test_alpaca_extreme_offset_timestamp_is_quarantined_without_aborting_siblings() -> None:
    raw_timestamp = "0001-01-01T00:00:00+14:00"
    payload = _fixture("alpaca_page.json")
    assert isinstance(payload, dict)
    bad_row = payload["news"][1]
    bad_row["created_at"] = raw_timestamp
    bad_row["url"] = "https://example.test/articles/extreme-timestamp"
    payload["news"] = [payload["news"][0], bad_row]
    key, secret = _credentials()

    page = AlpacaNewsProvider(key, secret, client=_JsonClient(payload), clock=lambda: NOW).fetch(
        _request()
    )

    assert [item.provider_item_id for item in page.items] == ["39012894"]
    assert [item.provider_item_id for item in page.rejected] == ["39012895"]
    assert raw_timestamp not in repr(page)


def test_alpaca_timestamp_failure_is_fixed_and_chain_free() -> None:
    raw_timestamp = "0001-01-01T00:00:00+14:00"

    with pytest.raises(ValueError, match="^invalid provider timestamp$") as captured:
        AlpacaNewsProvider._timestamp(raw_timestamp)

    rendered = "".join(
        (
            str(captured.value),
            repr(captured.value),
            "".join(format_exception(captured.value)),
        )
    )
    assert captured.value.__cause__ is None
    assert captured.value.__context__ is None
    assert raw_timestamp not in rendered


def test_alpaca_rejects_article_urls_with_percent_encoded_userinfo() -> None:
    user_marker = "user-marker"
    password_marker = "password-marker"
    payload = _fixture("alpaca_page.json")
    assert isinstance(payload, dict)
    row = payload["news"][0]
    row["url"] = (
        f"https://{user_marker}%40example.test:{password_marker}%2Fvalue@news.example.test/item"
    )
    payload["news"] = [row]
    key, secret = _credentials()

    page = AlpacaNewsProvider(key, secret, client=_JsonClient(payload), clock=lambda: NOW).fetch(
        _request()
    )

    assert page.items == ()
    assert [entry.provider_item_id for entry in page.rejected] == ["39012894"]
    rendered = repr(page)
    for forbidden in (user_marker, password_marker):
        assert forbidden not in rendered


def test_alpaca_article_userinfo_failure_is_fixed_and_chain_free() -> None:
    raw_url = "https://user-marker:password-marker@news.example.test/item"

    with pytest.raises(ValueError, match="^article URL is invalid$") as captured:
        AlpacaNewsProvider._article_url(raw_url)

    rendered = "".join(
        (
            str(captured.value),
            repr(captured.value),
            "".join(format_exception(captured.value)),
        )
    )
    assert captured.value.__cause__ is None
    assert captured.value.__context__ is None
    assert "user-marker" not in rendered
    assert "password-marker" not in rendered
