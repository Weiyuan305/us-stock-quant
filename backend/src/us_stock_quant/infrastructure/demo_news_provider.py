from __future__ import annotations

import json
import os
import stat
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import unquote, urlsplit, urlunsplit

from us_stock_quant.domain.news import (
    NewsFetchPage,
    NewsFetchRequest,
    NewsProviderCapabilities,
    NewsProviderProbe,
    NewsProviderState,
    ProviderNewsItem,
)
from us_stock_quant.infrastructure.provider_errors import ProviderError

_MAX_FILE_BYTES = 1024 * 1024
_EXPECTED_IDS = (
    "demo-sec-1",
    "demo-earnings-1",
    "demo-macro-1",
    "demo-recall-1",
    "demo-market-1",
    "demo-product-1",
)
_ROW_KEYS = {
    "provider_item_id",
    "source_name",
    "url",
    "title",
    "excerpt",
    "published_at",
    "fetched_at",
    "symbols",
    "is_official",
    "metadata",
    "event_at",
}
_METADATA_KEYS = {
    "demo-sec-1": {"source_kind", "form_type"},
    "demo-earnings-1": {"source_kind", "category"},
    "demo-macro-1": {"source_kind", "feed_category"},
    "demo-recall-1": {
        "source_kind",
        "dataset",
        "classification",
        "status",
        "affected_products",
        "product_type",
        "recalling_firm",
    },
    "demo-market-1": {"source_kind", "category"},
    "demo-product-1": {"source_kind", "category"},
}


class DemoNewsProvider:
    name = "demo"
    capabilities = NewsProviderCapabilities(
        market_wide=True,
        symbol_scoped=True,
        no_sla=True,
    )

    def __init__(self, path: Path) -> None:
        self._path = Path(path)

    def __repr__(self) -> str:
        return "DemoNewsProvider(configured=True)"

    @staticmethod
    def _timestamp(value: object, *, optional: bool = False) -> datetime | None:
        if value is None and optional:
            return None
        parsed: datetime | None = None
        if isinstance(value, str) and value.strip():
            try:
                candidate = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
                if candidate.tzinfo is not None and candidate.utcoffset() is not None:
                    parsed = candidate.astimezone(UTC)
            except (TypeError, ValueError, OverflowError, OSError):
                pass
        if parsed is None:
            raise ValueError("invalid demo timestamp")
        return parsed

    @staticmethod
    def _url(value: object) -> str:
        parsed = None
        if isinstance(value, str) and value.strip():
            try:
                parsed = urlsplit(value.strip())
            except (TypeError, ValueError, OverflowError, OSError):
                pass
        if (
            parsed is None
            or parsed.scheme != "https"
            or parsed.hostname != "example.com"
            or parsed.username is not None
            or parsed.password is not None
            or "@" in unquote(parsed.netloc)
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("invalid demo URL")
        return urlunsplit(("https", parsed.netloc, parsed.path, "", ""))

    @staticmethod
    def _text(value: object, *, maximum: int) -> str:
        if not isinstance(value, str) or not (normalized := value.strip()):
            raise ValueError("invalid demo text")
        if len(normalized) > maximum:
            raise ValueError("invalid demo text")
        return normalized

    def _row(self, raw: object, expected_id: str) -> ProviderNewsItem:
        if not isinstance(raw, dict) or set(raw) != _ROW_KEYS:
            raise ValueError("invalid demo row")
        provider_id = self._text(raw["provider_item_id"], maximum=200)
        if provider_id != expected_id:
            raise ValueError("invalid demo ID")
        source_name = self._text(raw["source_name"], maximum=200)
        title = self._text(raw["title"], maximum=200)
        if "Demo" not in source_name or not title.startswith("[演示]"):
            raise ValueError("demo context must be explicit")
        excerpt = self._text(raw["excerpt"], maximum=600)
        if not isinstance(raw["symbols"], list) or not all(
            isinstance(symbol, str) for symbol in raw["symbols"]
        ):
            raise ValueError("invalid demo symbols")
        if raw["is_official"] is not False:
            raise ValueError("demo items must be unofficial")
        metadata = raw["metadata"]
        if (
            not isinstance(metadata, dict)
            or set(metadata) != _METADATA_KEYS[provider_id]
            or metadata.get("source_kind") != "demo"
        ):
            raise ValueError("invalid demo metadata")
        published_at = self._timestamp(raw["published_at"])
        fetched_at = self._timestamp(raw["fetched_at"])
        assert published_at is not None and fetched_at is not None
        if (
            published_at.date().isoformat() != "2026-08-07"
            or fetched_at.date().isoformat() != "2026-08-07"
        ):
            raise ValueError("demo timestamps must be fixed")
        return ProviderNewsItem(
            provider=self.name,
            provider_item_id=provider_id,
            source_name=source_name,
            url=self._url(raw["url"]),
            title=title,
            excerpt=excerpt,
            published_at=published_at,
            fetched_at=fetched_at,
            symbols=tuple(raw["symbols"]),
            is_official=False,
            metadata=metadata,
            event_at=self._timestamp(raw["event_at"], optional=True),
        )

    def _items(self) -> tuple[ProviderNewsItem, ...]:
        result: tuple[ProviderNewsItem, ...] | None = None
        descriptor: int | None = None
        content: bytes | None = None
        try:
            flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
            flags |= getattr(os, "O_NOFOLLOW", 0)
            descriptor = os.open(self._path, flags)
            file_status = os.fstat(descriptor)
            if not stat.S_ISREG(file_status.st_mode) or file_status.st_size > _MAX_FILE_BYTES:
                raise ValueError
            chunks: list[bytes] = []
            remaining = _MAX_FILE_BYTES + 1
            while remaining:
                chunk = os.read(descriptor, min(64 * 1024, remaining))
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
            content = b"".join(chunks)
            if len(content) > _MAX_FILE_BYTES:
                raise ValueError
        except Exception:
            content = None
        finally:
            if descriptor is not None:
                try:
                    os.close(descriptor)
                except OSError:
                    content = None
        try:
            if content is None:
                raise ValueError
            payload = json.loads(content)
            if not isinstance(payload, list) or len(payload) != len(_EXPECTED_IDS):
                raise ValueError
            result = tuple(
                self._row(raw, expected_id)
                for raw, expected_id in zip(payload, _EXPECTED_IDS, strict=True)
            )
        except Exception:
            pass
        if result is None:
            raise ProviderError(
                "Demo News fixture is invalid.",
                category="schema_changed",
                retryable=False,
            ) from None
        return result

    def fetch(self, request: NewsFetchRequest) -> NewsFetchPage:
        del request
        return NewsFetchPage(
            self._items(),
            None,
            0,
            True,
            covered_symbols=("AAPL", "NVDA", "LLY", "MSFT", "AMZN", "META"),
        )

    def probe(self) -> NewsProviderProbe:
        failure = False
        try:
            self._items()
        except ProviderError:
            failure = True
        return NewsProviderProbe(
            provider=self.name,
            configured=True,
            state=(NewsProviderState.UNAVAILABLE if failure else NewsProviderState.HEALTHY),
            capabilities=self.capabilities,
            message="Demo News fixture is invalid." if failure else None,
        )
