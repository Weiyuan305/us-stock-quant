from __future__ import annotations

import json
import os
import signal
from datetime import UTC, datetime
from pathlib import Path

import pytest

from us_stock_quant.domain.news import NewsFetchRequest, NewsProviderState
from us_stock_quant.infrastructure.demo_news_provider import DemoNewsProvider
from us_stock_quant.infrastructure.provider_errors import ProviderError

PROJECT_ROOT = Path(__file__).parents[3]


def _request() -> NewsFetchRequest:
    return NewsFetchRequest(
        since=datetime(2030, 1, 1, tzinfo=UTC),
        until=datetime(2030, 1, 2, tzinfo=UTC),
        universe=(),
        cursor=None,
        limit=1,
        scope="holdings",
    )


def test_demo_provider_is_stable_and_covers_multiple_event_types() -> None:
    provider = DemoNewsProvider(PROJECT_ROOT / "data/demo/news.json")

    page = provider.fetch(_request())

    assert [item.provider_item_id for item in page.items] == [
        "demo-sec-1",
        "demo-earnings-1",
        "demo-macro-1",
        "demo-recall-1",
        "demo-market-1",
        "demo-product-1",
    ]
    assert [item.symbols for item in page.items] == [
        ("AAPL",),
        ("NVDA",),
        (),
        ("LLY",),
        ("MSFT", "AMZN"),
        ("META",),
    ]
    assert page.items[1].event_at is not None
    assert page.items[1].event_at > page.items[1].published_at
    assert all(item.published_at.date().isoformat() == "2026-08-07" for item in page.items)
    assert all(item.url.startswith("https://example.com/") for item in page.items)
    assert all(item.is_official is False for item in page.items)
    assert all(dict(item.metadata)["source_kind"] == "demo" for item in page.items)
    assert page.request_count == 0
    assert page.covered_symbols == ("AAPL", "NVDA", "LLY", "MSFT", "AMZN", "META")
    assert page.exhausted is True
    assert page.next_cursor is None
    assert provider.name == "demo"
    assert provider.capabilities.market_wide is True
    assert provider.capabilities.symbol_scoped is True
    assert provider.capabilities.no_sla is True
    assert repr(provider) == "DemoNewsProvider(configured=True)"


def test_demo_provider_ignores_live_window_and_is_repeatable() -> None:
    provider = DemoNewsProvider(PROJECT_ROOT / "data/demo/news.json")
    assert provider.fetch(_request()) == provider.fetch(_request())


@pytest.mark.parametrize(
    "mutation", ["extra", "missing", "wrong_official", "bad_url", "wrong_fetched_date"]
)
def test_demo_provider_rejects_corrupt_exact_schema(tmp_path: Path, mutation: str) -> None:
    rows = json.loads((PROJECT_ROOT / "data/demo/news.json").read_text())
    if mutation == "extra":
        rows.append(dict(rows[0], provider_item_id="demo-extra"))
    elif mutation == "missing":
        rows.pop()
    elif mutation == "wrong_official":
        rows[0]["is_official"] = True
    elif mutation == "wrong_fetched_date":
        rows[0]["fetched_at"] = "2026-08-08T13:05:00Z"
    else:
        rows[0]["url"] = "https://user:password@example.com/private?token=secret"
    path = tmp_path / "news.json"
    path.write_text(json.dumps(rows))
    provider = DemoNewsProvider(path)

    with pytest.raises(ProviderError) as captured:
        provider.fetch(_request())

    assert str(captured.value) == "Demo News fixture is invalid."
    assert captured.value.category == "schema_changed"
    assert captured.value.retryable is False
    assert captured.value.__cause__ is captured.value.__context__ is None
    assert provider.probe().state is NewsProviderState.UNAVAILABLE
    assert provider.probe().message == "Demo News fixture is invalid."


def test_demo_provider_rejects_oversize_file_without_reading_it_as_news(tmp_path: Path) -> None:
    path = tmp_path / "news.json"
    path.write_bytes(b"[" + b"x" * (1024 * 1024) + b"]")
    provider = DemoNewsProvider(path)

    with pytest.raises(ProviderError, match=r"^Demo News fixture is invalid\.$"):
        provider.fetch(_request())


def test_demo_provider_rejects_symlink_without_following_it(tmp_path: Path) -> None:
    path = tmp_path / "news-link.json"
    path.symlink_to(PROJECT_ROOT / "data/demo/news.json")
    provider = DemoNewsProvider(path)

    with pytest.raises(ProviderError) as captured:
        provider.fetch(_request())

    assert captured.value.__cause__ is captured.value.__context__ is None
    assert str(path) not in "".join((str(captured.value), repr(captured.value)))


def test_demo_provider_rejects_fifo_without_blocking(tmp_path: Path) -> None:
    path = tmp_path / "news.fifo"
    os.mkfifo(path)
    provider = DemoNewsProvider(path)

    interrupted = False

    def interrupt(signum: int, frame: object) -> None:
        nonlocal interrupted
        del signum, frame
        interrupted = True
        raise TimeoutError("blocking FIFO read")

    previous = signal.signal(signal.SIGALRM, interrupt)
    try:
        signal.setitimer(signal.ITIMER_REAL, 0.25)
        with pytest.raises(ProviderError):
            provider.fetch(_request())
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)

    assert interrupted is False


def test_demo_provider_probe_is_healthy_only_after_full_validation() -> None:
    probe = DemoNewsProvider(PROJECT_ROOT / "data/demo/news.json").probe()
    assert probe.configured is True
    assert probe.state is NewsProviderState.HEALTHY
    assert probe.message is None
