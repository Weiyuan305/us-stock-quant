from datetime import UTC, datetime, timedelta

from us_stock_quant.application.news_processing import (
    ClusterCandidate,
    EventClusterer,
    ImportanceContext,
    ImportanceEngine,
    ImportanceResult,
    TickerResolver,
    classify_event_type,
    normalize_source_item,
)
from us_stock_quant.domain.news import (
    NewsEventType,
    NewsImportance,
    NewsUniverseIdentity,
    ProviderNewsItem,
    ResolvedSymbol,
)

NOW = datetime(2026, 8, 7, 12, tzinfo=UTC)


def item_factory(**overrides: object) -> ProviderNewsItem:
    values: dict[str, object] = {
        "provider": "demo",
        "provider_item_id": "item-1",
        "source_name": "Demo Wire",
        "url": "https://wire.test/article",
        "title": "Apple reports results",
        "excerpt": "Short excerpt.",
        "published_at": NOW,
        "fetched_at": NOW,
        "symbols": (),
        "is_official": False,
        "metadata": {},
    }
    values.update(overrides)
    return ProviderNewsItem(**values)  # type: ignore[arg-type]


def test_normalizer_removes_tracking_parameters_and_builds_stable_hash() -> None:
    left = item_factory(
        url="HTTPS://WIRE.TEST/a?utm_source=x&id=7&campaign=y#top",
        title="  Apple  Reports Results ",
    )
    right = item_factory(url="https://wire.test/a?id=7", title="Apple Reports Results")

    assert normalize_source_item(left).canonical_url == "https://wire.test/a?id=7"
    assert normalize_source_item(left).content_hash == normalize_source_item(right).content_hash


def test_resolver_prefers_explicit_symbol_then_cik_and_quarantines_weak_name() -> None:
    universe = (
        NewsUniverseIdentity("AAPL", "Apple Inc.", ("APPLE COMPUTER",), "0000320193"),
        NewsUniverseIdentity("APP", "AppLovin Corporation", (), "0001751008"),
    )

    explicit = TickerResolver().resolve(item_factory(symbols=("AAPL",)), universe)
    cik = TickerResolver().resolve(item_factory(metadata={"cik": "320193"}), universe)
    weak = TickerResolver().resolve(
        item_factory(title="Apple harvest outlook", symbols=()), universe
    )

    assert explicit[0].ticker == "AAPL" and explicit[0].confidence == 1.0
    assert cik[0].ticker == "AAPL" and cik[0].confidence == 1.0
    assert weak == ()


def test_resolver_uses_explicit_metadata_symbol() -> None:
    universe = (NewsUniverseIdentity("AAPL", "Apple Inc."),)

    result = TickerResolver().resolve(item_factory(metadata={"symbol": "aapl"}), universe)

    assert result == (ResolvedSymbol("AAPL", 1.0, "provider_symbol"),)


def test_clusterer_merges_cross_source_reprints_by_shared_symbol() -> None:
    first = normalize_source_item(
        item_factory(provider="alpaca", title="Nvidia issues new guidance")
    )
    second = normalize_source_item(
        item_factory(
            provider="finnhub", title="Nvidia issues new guidance", provider_item_id="item-2"
        )
    )

    assert EventClusterer(similarity_threshold=0.92, window_hours=36).same_event(
        first, second, symbols=("NVDA",)
    ) is True


def test_importance_exposes_each_rule_without_touching_factor_scores() -> None:
    result = ImportanceEngine().score(
        ImportanceContext(
            event_type=NewsEventType.SEC_FILING,
            official=True,
            holding=True,
            top30=True,
            independent_sources=2,
            affected_symbols=1,
            age_hours=1,
            conflicting_sources=False,
            minimum_symbol_confidence=0.98,
        )
    )

    assert result.importance is NewsImportance.CRITICAL
    assert result.score == 100
    assert [entry.rule for entry in result.contributions] == [
        "official",
        "material_event",
        "holding",
        "top30",
        "corroboration",
        "recency",
    ]


def test_clusterer_uses_provider_id_before_url_and_versions_observable_changes() -> None:
    first = normalize_source_item(item_factory(provider="sec", provider_item_id="abc"))
    reprint = normalize_source_item(
        item_factory(
            provider="sec",
            provider_item_id="abc",
            url="https://other.test/same-id",
            fetched_at=NOW + timedelta(hours=1),
        )
    )
    clusterer = EventClusterer()

    assert clusterer.same_event(first, reprint, symbols=()) is True


def test_clusterer_does_not_fuzzy_merge_when_candidate_symbol_is_not_shared() -> None:
    item = normalize_source_item(
        item_factory(title="Nvidia issues new guidance", symbols=("AAPL",))
    )
    candidate = ClusterCandidate(
        cluster_id="candidate",
        item=normalize_source_item(
            item_factory(
                provider="other",
                provider_item_id="item-2",
                url="https://other.test/nvidia-guidance",
                title="Nvidia issues new guidance",
                symbols=("NVDA",),
            )
        ),
        symbols=(ResolvedSymbol("NVDA", 1.0, "provider_symbol"),),
    )

    assert EventClusterer().assign(item, (candidate,)) is None


def test_classifier_applies_filing_and_earnings_precedence() -> None:
    filing = item_factory(
        provider="sec", title="Company issues earnings guidance", metadata={"form_type": "8-K"}
    )
    earnings = item_factory(title="Company reports results and guidance")

    assert classify_event_type(filing) is NewsEventType.SEC_FILING
    assert classify_event_type(earnings) is NewsEventType.EARNINGS


def test_clusterer_versions_only_when_an_observable_event_field_changes() -> None:
    clusterer = EventClusterer()
    importance = ImportanceResult(NewsImportance.NORMAL, 10, ())
    source = normalize_source_item(item_factory(title="Company launches product"))
    first = clusterer.version(
        None,
        "cluster",
        (source,),
        (),
        NewsEventType.PRODUCT,
        importance,
        NOW,
    )
    unchanged = clusterer.version(
        first,
        "cluster",
        (source,),
        (),
        NewsEventType.PRODUCT,
        importance,
        NOW + timedelta(hours=1),
    )
    changed_source = normalize_source_item(
        item_factory(title="Company launches a new product", provider_item_id="item-2")
    )
    changed = clusterer.version(
        first,
        "cluster",
        (changed_source,),
        (),
        NewsEventType.PRODUCT,
        importance,
        NOW + timedelta(hours=1),
    )

    assert first.id == "cluster-v1"
    assert unchanged is first
    assert changed.id == "cluster-v2"
    assert changed.first_seen_at == first.first_seen_at
