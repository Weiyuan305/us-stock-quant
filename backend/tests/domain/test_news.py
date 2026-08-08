from dataclasses import FrozenInstanceError
from datetime import UTC, datetime, timedelta, timezone

import pytest

from us_stock_quant.domain.news import (
    ImportanceContribution,
    NewsEventType,
    NewsImportance,
    NewsProviderCapabilities,
    NewsProviderProbe,
    NewsProviderState,
    NewsRunPhase,
    NewsRunStatus,
    NewsScope,
    NewsUniverseIdentity,
    NormalizedSourceItem,
    ProviderNewsItem,
    RejectedProviderItem,
    ResolvedSymbol,
)

NOW = datetime(2026, 8, 7, 12, tzinfo=UTC)


def provider_item(**overrides: object) -> ProviderNewsItem:
    values: dict[str, object] = {
        "provider": "demo",
        "provider_item_id": "1",
        "source_name": "Demo Wire",
        "url": "https://example.com/a",
        "title": "Apple files a material report",
        "excerpt": "short excerpt",
        "published_at": NOW,
        "fetched_at": NOW,
        "symbols": ("AAPL",),
        "is_official": False,
        "metadata": {},
    }
    values.update(overrides)
    return ProviderNewsItem(**values)  # type: ignore[arg-type]


def test_provider_item_rejects_future_timestamp_and_full_body() -> None:
    with pytest.raises(ValueError, match="future"):
        provider_item(published_at=NOW + timedelta(minutes=6))

    with pytest.raises(ValueError, match="600"):
        provider_item(excerpt="x" * 601)


def test_provider_item_allows_vendor_event_time_in_the_future_without_inferring_it() -> None:
    item = provider_item(event_at=NOW + timedelta(days=30))

    assert item.event_at == NOW + timedelta(days=30)
    assert provider_item().event_at is None


def test_universe_identity_normalizes_symbol_aliases_and_cik() -> None:
    identity = NewsUniverseIdentity(
        ticker="brk.b",
        name="Berkshire Hathaway Inc.",
        aliases=("Berkshire", "berkshire", "BRK.B"),
        cik="1067983",
    )

    assert identity.ticker == "BRK-B"
    assert identity.cik == "0001067983"
    assert identity.aliases == ("BERKSHIRE", "BRK-B")


def test_provider_item_normalizes_timestamps_tickers_and_nested_metadata_immutably() -> None:
    offset_time = datetime(2026, 8, 7, 20, tzinfo=timezone(timedelta(hours=8)))
    item = provider_item(
        published_at=offset_time,
        fetched_at=offset_time,
        symbols=("brk.b", "aapl"),
        metadata={
            "author": "Reuters",
            "entities": [{"symbol": "AAPL", "name": "Apple", "match_score": 1.0}],
        },
    )

    assert item.published_at == NOW
    assert item.fetched_at == NOW
    assert item.symbols == ("BRK-B", "AAPL")
    assert item.metadata == {
        "author": "Reuters",
        "entities": ({"symbol": "AAPL", "name": "Apple", "match_score": 1.0},),
    }
    with pytest.raises(TypeError):
        item.metadata["author"] = "Changed"  # type: ignore[index]
    with pytest.raises(TypeError):
        item.metadata["entities"][0]["name"] = "Changed"  # type: ignore[index]
    with pytest.raises(FrozenInstanceError):
        item.title = "Changed"  # type: ignore[misc]


@pytest.mark.parametrize(
    ("metadata", "match"),
    [
        ({"api_token": "secret"}, "metadata key"),
        ({"author": {"secret": "value"}}, "metadata key"),
        ({"entities": [object()]}, "JSON"),
    ],
)
def test_provider_item_rejects_unsafe_or_non_json_metadata(
    metadata: object, match: str
) -> None:
    with pytest.raises(ValueError, match=match):
        provider_item(metadata=metadata)


def test_metadata_and_safe_fields_reject_forbidden_raw_payloads_at_any_depth() -> None:
    with pytest.raises(ValueError, match="not allowed"):
        provider_item(metadata={"entities": [{"RAW-PAYLOAD": "untrusted record"}]})

    with pytest.raises(ValueError, match="not allowed"):
        RejectedProviderItem(
            provider="demo",
            provider_item_id="1",
            reason="invalid record",
            safe_fields={"validation_fields": [{"article_body": "full article"}]},
        )


def test_metadata_and_safe_fields_reject_overlong_string_values() -> None:
    with pytest.raises(ValueError, match="1000"):
        provider_item(metadata={"related": ["x" * 1001]})

    with pytest.raises(ValueError, match="1000"):
        RejectedProviderItem(
            provider="demo",
            provider_item_id="1",
            reason="invalid record",
            safe_fields={"validation_fields": ["x" * 1001]},
        )


def test_metadata_allows_content_type_without_retaining_article_content() -> None:
    item = provider_item(metadata={"content_type": "application/json"})
    rejection = RejectedProviderItem(
        provider="demo",
        provider_item_id="1",
        reason="invalid record",
        safe_fields={"content_type": "application/json"},
    )

    assert item.metadata == {"content_type": "application/json"}
    assert rejection.safe_fields == {"content_type": "application/json"}


@pytest.mark.parametrize(
    "metadata",
    [
        {"articleContent": "full article"},
        {"description": "unbounded summary"},
        {"data": ["chunked", "payload"]},
        {"entities": [{"unknown": "nested value"}]},
    ],
)
def test_metadata_rejects_unknown_keys_at_every_nesting_depth(metadata: object) -> None:
    with pytest.raises(ValueError, match="not allowed"):
        provider_item(metadata=metadata)


def test_metadata_and_safe_fields_enforce_total_serialized_byte_budgets() -> None:
    with pytest.raises(ValueError, match="4096"):
        provider_item(metadata={"related": ["x" * 1000] * 5})

    with pytest.raises(ValueError, match="2048"):
        RejectedProviderItem(
            provider="demo",
            provider_item_id="1",
            reason="invalid record",
            safe_fields={"validation_fields": ["x" * 1000] * 3},
        )


def test_metadata_rejects_caller_supplied_tuple_before_freezing() -> None:
    with pytest.raises(ValueError, match="JSON-compatible"):
        provider_item(metadata={"related": ("AAPL", "MSFT")})


def test_metadata_contract_accepts_provider_adapter_representative_fields() -> None:
    item = provider_item(
        metadata={
            "author": "Reuters",
            "images": 0,
            "form_type": "8-K",
            "cik": "0000320193",
            "category": "filing",
            "related": ["AAPL", "MSFT"],
            "entities": [{"symbol": "AAPL", "name": "Apple", "match_score": 1.0}],
            "overall_sentiment_label": "Neutral",
            "overall_sentiment_score": 0.1,
            "sentiment_score": 0.1,
            "feed_category": "Monetary Policy",
            "affected_products": ["Device"],
            "recalling_firm": "Example FDA Firm",
            "product_type": "Medical device",
            "event_code": "Z-1234-2026",
        }
    )

    assert item.metadata["form_type"] == "8-K"
    assert item.metadata["related"] == ("AAPL", "MSFT")
    assert item.metadata["entities"][0]["symbol"] == "AAPL"  # type: ignore[index]
    assert item.metadata["feed_category"] == "Monetary Policy"
    assert item.metadata["recalling_firm"] == "Example FDA Firm"


def test_safe_fields_contract_accepts_adapter_quarantine_fields() -> None:
    rejected = RejectedProviderItem(
        provider="demo",
        provider_item_id="1",
        reason="invalid record",
        safe_fields={
            "provider_item_id": "1",
            "title_hash": "abc123",
            "url_host": "example.com",
            "validation_fields": ["published_at", "url"],
            "content_type": "application/json",
        },
    )

    assert rejected.safe_fields["provider_item_id"] == "1"
    assert rejected.safe_fields["validation_fields"] == ("published_at", "url")


def test_other_value_contracts_validate_and_normalize() -> None:
    normalized = NormalizedSourceItem(
        provider="demo",
        provider_item_id="1",
        source_name="Demo Wire",
        canonical_url="https://example.com/a",
        title="Apple report",
        excerpt=None,
        published_at=NOW,
        fetched_at=NOW,
        content_hash="hash",
        symbols=("brk.b",),
        metadata={"category": "filing"},
    )
    resolved = ResolvedSymbol(ticker="brk.b", confidence=0.86, match_basis="alias")
    contribution = ImportanceContribution(rule="official", points=30, reason="SEC filing")
    rejection = RejectedProviderItem(
        provider="demo",
        provider_item_id="1",
        reason="bad timestamp",
        safe_fields={"url_host": "example.com"},
    )
    probe = NewsProviderProbe(
        provider="demo",
        configured=True,
        state=NewsProviderState.HEALTHY,
        capabilities=NewsProviderCapabilities(market_wide=True, symbol_scoped=False),
    )

    assert normalized.symbols == ("BRK-B",)
    assert resolved.ticker == "BRK-B"
    assert contribution.points == 30
    assert rejection.safe_fields == {"url_host": "example.com"}
    assert probe.capabilities.supports_cursor is False
    with pytest.raises(ValueError, match="confidence"):
        ResolvedSymbol(ticker="AAPL", confidence=1.01, match_basis="symbol")
    with pytest.raises(ValueError, match="safe_fields key"):
        RejectedProviderItem("demo", None, "bad", {"authorization": "no"})


def test_provider_probe_rejects_contradictory_configuration_state() -> None:
    capabilities = NewsProviderCapabilities(market_wide=True, symbol_scoped=False)

    with pytest.raises(ValueError, match="UNCONFIGURED"):
        NewsProviderProbe(
            provider="demo",
            configured=False,
            state=NewsProviderState.HEALTHY,
            capabilities=capabilities,
        )
    with pytest.raises(ValueError, match="cannot be UNCONFIGURED"):
        NewsProviderProbe(
            provider="demo",
            configured=True,
            state=NewsProviderState.UNCONFIGURED,
            capabilities=capabilities,
        )


def test_provider_probe_allows_configured_pending_healthy_and_public_sources() -> None:
    capabilities = NewsProviderCapabilities(market_wide=True, symbol_scoped=False)
    public_capabilities = NewsProviderCapabilities(
        market_wide=False,
        symbol_scoped=True,
        official=True,
    )

    pending = NewsProviderProbe("demo", True, NewsProviderState.PENDING, capabilities)
    healthy = NewsProviderProbe("demo", True, NewsProviderState.HEALTHY, capabilities)
    unconfigured = NewsProviderProbe("demo", False, NewsProviderState.UNCONFIGURED, capabilities)
    public_source = NewsProviderProbe("sec", True, NewsProviderState.PENDING, public_capabilities)

    assert pending.state is NewsProviderState.PENDING
    assert healthy.state is NewsProviderState.HEALTHY
    assert unconfigured.state is NewsProviderState.UNCONFIGURED
    assert public_source.capabilities.official is True


def test_news_enum_values_remain_separate_from_quant_scores() -> None:
    assert [item.value for item in NewsImportance] == [
        "critical",
        "high",
        "normal",
        "low_confidence",
    ]
    assert [item.value for item in NewsEventType] == [
        "sec_filing",
        "earnings",
        "guidance",
        "merger",
        "regulatory",
        "product",
        "management",
        "macro",
        "recall",
        "market",
        "other",
    ]
    assert [item.value for item in NewsRunStatus] == [
        "running",
        "succeeded",
        "partial",
        "failed",
        "skipped",
    ]
    assert [item.value for item in NewsRunPhase] == ["fixed", "incremental"]
    assert [item.value for item in NewsScope] == ["all", "holdings", "top30"]
    assert NewsProviderCapabilities(market_wide=True, symbol_scoped=False).market_wide is True
