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
        metadata={"author": "Reuters", "details": {"images": 0}, "tags": ["filing"]},
    )

    assert item.published_at == NOW
    assert item.fetched_at == NOW
    assert item.symbols == ("BRK-B", "AAPL")
    assert item.metadata == {
        "author": "Reuters",
        "details": {"images": 0},
        "tags": ("filing",),
    }
    with pytest.raises(TypeError):
        item.metadata["author"] = "Changed"  # type: ignore[index]
    with pytest.raises(TypeError):
        item.metadata["details"]["images"] = 1  # type: ignore[index]
    with pytest.raises(FrozenInstanceError):
        item.title = "Changed"  # type: ignore[misc]


@pytest.mark.parametrize(
    ("metadata", "match"),
    [
        ({"api_token": "secret"}, "metadata key"),
        ({"author": {"secret": "value"}}, "metadata key"),
        ({"author": {"score": object()}}, "JSON"),
    ],
)
def test_provider_item_rejects_unsafe_or_non_json_metadata(
    metadata: object, match: str
) -> None:
    with pytest.raises(ValueError, match=match):
        provider_item(metadata=metadata)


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
        metadata={"kind": "filing"},
    )
    resolved = ResolvedSymbol(ticker="brk.b", confidence=0.86, match_basis="alias")
    contribution = ImportanceContribution(rule="official", points=30, reason="SEC filing")
    rejection = RejectedProviderItem(
        provider="demo", provider_item_id="1", reason="bad timestamp", safe_fields={"url": "x"}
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
    assert rejection.safe_fields == {"url": "x"}
    assert probe.capabilities.supports_cursor is False
    with pytest.raises(ValueError, match="confidence"):
        ResolvedSymbol(ticker="AAPL", confidence=1.01, match_basis="symbol")
    with pytest.raises(ValueError, match="safe_fields key"):
        RejectedProviderItem("demo", None, "bad", {"authorization": "no"})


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
