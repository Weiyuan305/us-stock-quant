from __future__ import annotations

import base64
import json
import re
import xml.etree.ElementTree as ET
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from urllib.parse import unquote, urlsplit, urlunsplit

from us_stock_quant.domain.news import (
    NewsFetchPage,
    NewsFetchRequest,
    NewsProviderProbe,
    NewsProviderState,
    ProviderNewsItem,
    RejectedProviderItem,
)
from us_stock_quant.infrastructure.news_provider_base import (
    NEWS_PROVIDER_CAPABILITIES,
    NewsHttpClient,
    NewsTextResponse,
    sanitize_http_validator,
)
from us_stock_quant.infrastructure.provider_errors import ProviderError

DEFAULT_FEDERAL_RESERVE_FEEDS = (
    ("press_releases", "https://www.federalreserve.gov/feeds/press_all.xml"),
    ("monetary_policy", "https://www.federalreserve.gov/feeds/press_monetary.xml"),
    ("speeches", "https://www.federalreserve.gov/feeds/speeches.xml"),
    ("testimony", "https://www.federalreserve.gov/feeds/testimony.xml"),
    ("enforcement", "https://www.federalreserve.gov/feeds/press_enforcement.xml"),
    ("statistical_releases", "https://www.federalreserve.gov/feeds/datadownload.xml"),
)
_CATEGORY = re.compile(r"[a-z][a-z0-9_]{0,63}")
_SENSITIVE_VALUE = re.compile(r"key|secret|token|authorization|bearer(?:\s|$)", re.IGNORECASE)
_TAG = re.compile(r"<[^>]*>")
_MAX_CURSOR_BYTES = 16_384
_MAX_VENDOR_TEXT = 200
_MAX_FEED_ENTRIES = 500
_MAX_STATISTICAL_ARCHIVE_ENTRIES = 2_000
_OFFICIAL_HTML_ENTITIES = {"&mdash;": "—", "&ndash;": "–"}


class FederalReserveNewsProvider:
    name = "federal_reserve"
    capabilities = NEWS_PROVIDER_CAPABILITIES[name]

    def __init__(
        self,
        *,
        feeds: tuple[tuple[str, str], ...] = DEFAULT_FEDERAL_RESERVE_FEEDS,
        client: NewsHttpClient | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._feeds = self._validate_feeds(feeds)
        self._client = client or NewsHttpClient(self.name)
        self._clock = clock

    def __repr__(self) -> str:
        return "FederalReserveNewsProvider(configured=True)"

    @staticmethod
    def _validate_feeds(feeds: tuple[tuple[str, str], ...]) -> tuple[tuple[str, str], ...]:
        valid = isinstance(feeds, tuple) and 1 <= len(feeds) <= 12
        result: list[tuple[str, str]] = []
        seen: set[str] = set()
        if valid:
            for entry in feeds:
                if not isinstance(entry, tuple) or len(entry) != 2:
                    valid = False
                    break
                category, url = entry
                if (
                    not isinstance(category, str)
                    or _CATEGORY.fullmatch(category) is None
                    or category in seen
                    or not isinstance(url, str)
                ):
                    valid = False
                    break
                try:
                    parsed = urlsplit(url)
                except (TypeError, ValueError, OverflowError, OSError):
                    valid = False
                    break
                if (
                    parsed.scheme != "https"
                    or parsed.hostname not in {"federalreserve.gov", "www.federalreserve.gov"}
                    or parsed.username is not None
                    or parsed.password is not None
                    or "@" in unquote(parsed.netloc)
                    or not parsed.path.startswith("/feeds/")
                    or parsed.query
                    or parsed.fragment
                ):
                    valid = False
                    break
                seen.add(category)
                result.append((category, url))
        if not valid:
            raise ValueError("invalid Federal Reserve feed allowlist")
        return tuple(result)

    @staticmethod
    def _validator(value: object) -> str | None:
        return sanitize_http_validator(value if isinstance(value, str) else None)

    def _cursor(self, value: str | None) -> dict[str, dict[str, str | None]]:
        empty = {category: {"etag": None, "last_modified": None} for category, _ in self._feeds}
        if value is None:
            return empty
        invalid = False
        try:
            if len(value.encode()) > _MAX_CURSOR_BYTES:
                raise ValueError
            padded = value + "=" * (-len(value) % 4)
            decoded = base64.b64decode(padded, altchars=b"-_", validate=True)
            if len(decoded) > _MAX_CURSOR_BYTES:
                raise ValueError
            payload = json.loads(decoded)
            if not isinstance(payload, dict) or set(payload) != {"as_of", "feeds"}:
                raise ValueError
            as_of = payload["as_of"]
            if not isinstance(as_of, str):
                raise ValueError
            parsed_as_of = datetime.fromisoformat(as_of.replace("Z", "+00:00"))
            if parsed_as_of.tzinfo is None or parsed_as_of.utcoffset() is None:
                raise ValueError
            feed_state = payload["feeds"]
            if not isinstance(feed_state, dict) or set(feed_state) != set(empty):
                raise ValueError
            for category, raw in feed_state.items():
                if not isinstance(raw, dict) or set(raw) != {"etag", "last_modified"}:
                    raise ValueError
                for key in ("etag", "last_modified"):
                    raw_value = raw.get(key)
                    if raw_value is None:
                        empty[category][key] = None
                    else:
                        sanitized = self._validator(raw_value)
                        if sanitized is None:
                            raise ValueError
                        empty[category][key] = sanitized
            if self._encode_cursor(parsed_as_of, empty) != value:
                raise ValueError
        except Exception:
            invalid = True
        if invalid:
            raise ValueError("invalid Federal Reserve news cursor") from None
        return empty

    @staticmethod
    def _encode_cursor(as_of: datetime, feeds: Mapping[str, Mapping[str, str | None]]) -> str:
        payload = {
            "as_of": as_of.astimezone(UTC).isoformat(),
            "feeds": {
                category: {
                    "etag": validators.get("etag"),
                    "last_modified": validators.get("last_modified"),
                }
                for category, validators in feeds.items()
            },
        }
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        cursor = base64.urlsafe_b64encode(encoded).decode().rstrip("=")
        if len(cursor.encode()) > _MAX_CURSOR_BYTES:
            raise ValueError("invalid Federal Reserve news cursor")
        return cursor

    @staticmethod
    def _safe_client_error(error: Exception) -> tuple[str, bool, int | None, float | None]:
        if isinstance(error, ProviderError):
            return (
                error.category,
                error.retryable,
                error.status_code,
                error.retry_after_seconds,
            )
        return ("unavailable", True, None, None)

    def _get_text_response(self, url: str, headers: Mapping[str, str]) -> NewsTextResponse:
        failure: tuple[str, bool, int | None, float | None] | None = None
        try:
            return self._client.get_text_response(url, headers=headers, allow_not_modified=True)
        except Exception as error:
            failure = self._safe_client_error(error)
        assert failure is not None
        category, retryable, status_code, retry_after = failure
        raise ProviderError(
            "Federal Reserve News request failed.",
            category=category,
            retryable=retryable,
            status_code=status_code,
            retry_after_seconds=retry_after,
        ) from None

    @staticmethod
    def _local_name(tag: str) -> str:
        return tag.rsplit("}", 1)[-1].lower()

    @classmethod
    def _child(cls, element: ET.Element, *names: str) -> ET.Element | None:
        expected = set(names)
        for child in element:
            if cls._local_name(child.tag) in expected:
                return child
        return None

    @classmethod
    def _child_text(cls, element: ET.Element, *names: str) -> str | None:
        child = cls._child(element, *names)
        if child is None:
            return None
        text = "".join(child.itertext()).strip()
        return text or None

    @staticmethod
    def _bounded_text(value: object, *, required: bool = False) -> str | None:
        if isinstance(value, str) and (normalized := " ".join(value.split())):
            if len(normalized) <= _MAX_VENDOR_TEXT:
                return normalized
        if required:
            raise ValueError("provider text is invalid")
        return None

    @staticmethod
    def _provider_id(value: object) -> str:
        if not isinstance(value, str) or not (normalized := value.strip()):
            raise ValueError("provider ID is invalid")
        if len(normalized) > 200 or "?" in normalized or _SENSITIVE_VALUE.search(normalized):
            raise ValueError("provider ID is invalid")
        return normalized

    @classmethod
    def _element_provider_id(cls, element: ET.Element) -> str:
        value = cls._child_text(element, "guid", "id")
        if value is None:
            value = next(
                (
                    attribute
                    for key, attribute in element.attrib.items()
                    if cls._local_name(key) == "about"
                ),
                None,
            )
        return cls._provider_id(value)

    @staticmethod
    def _timestamp(value: object) -> datetime:
        parsed: datetime | None = None
        if isinstance(value, str) and value.strip():
            candidate = value.strip()
            try:
                parsed = parsedate_to_datetime(candidate)
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=UTC)
                parsed = parsed.astimezone(UTC)
            except (TypeError, ValueError, OverflowError, OSError):
                try:
                    iso = datetime.fromisoformat(candidate.replace("Z", "+00:00"))
                    if iso.tzinfo is not None and iso.utcoffset() is not None:
                        parsed = iso.astimezone(UTC)
                except (TypeError, ValueError, OverflowError, OSError):
                    pass
        if parsed is None:
            raise ValueError("provider timestamp is invalid") from None
        return parsed

    @staticmethod
    def _official_url(value: object) -> str:
        parsed = None
        if isinstance(value, str) and value.strip():
            try:
                parsed = urlsplit(value.strip())
            except (TypeError, ValueError, OverflowError, OSError):
                pass
        if (
            parsed is None
            or parsed.scheme.lower() not in {"http", "https"}
            or parsed.hostname not in {"federalreserve.gov", "www.federalreserve.gov"}
            or parsed.username is not None
            or parsed.password is not None
            or "@" in unquote(parsed.netloc)
        ):
            raise ValueError("official URL is invalid") from None
        return urlunsplit(("https", parsed.netloc, parsed.path, "", ""))

    def _item(
        self, element: ET.Element, *, category: str, fetched_at: datetime
    ) -> ProviderNewsItem:
        provider_id = self._element_provider_id(element)
        title = self._bounded_text(self._child_text(element, "title"), required=True)
        assert title is not None
        published_at = self._timestamp(
            self._child_text(element, "pubdate", "published", "updated", "date")
        )
        link_element = self._child(element, "link")
        link: str | None = None
        if link_element is not None:
            link = link_element.attrib.get("href") or (link_element.text or "").strip()
        excerpt_value = self._child_text(element, "description", "summary")
        excerpt = None
        if excerpt_value is not None:
            excerpt = " ".join(_TAG.sub(" ", excerpt_value).split())[:600] or None
        event_at = None
        event_value = self._child_text(element, "event_at", "release_time")
        if event_value is not None:
            try:
                candidate = self._timestamp(event_value)
                if candidate > published_at:
                    event_at = candidate
            except ValueError:
                pass
        return ProviderNewsItem(
            provider=self.name,
            provider_item_id=provider_id,
            source_name="Federal Reserve",
            url=self._official_url(link),
            title=title,
            excerpt=excerpt,
            published_at=published_at,
            fetched_at=fetched_at,
            symbols=(),
            is_official=True,
            metadata={"feed_category": category},
            event_at=event_at,
        )

    def _parse_feed(
        self,
        text: str,
        *,
        category: str,
        fetched_at: datetime,
        seen_ids: set[str],
        since: datetime,
        until: datetime,
        entry_limit: int,
    ) -> tuple[list[ProviderNewsItem], list[RejectedProviderItem]]:
        rows: list[ET.Element] = []
        invalid = False
        try:
            normalized_text = text
            for entity, replacement in _OFFICIAL_HTML_ENTITIES.items():
                normalized_text = normalized_text.replace(entity, replacement)
            root = ET.fromstring(normalized_text)
            if self._local_name(root.tag) not in {"rss", "feed", "rdf"}:
                raise ValueError
            scan_limit = (
                _MAX_STATISTICAL_ARCHIVE_ENTRIES
                if category == "statistical_releases"
                else _MAX_FEED_ENTRIES
            )
            for element in root.iter():
                if self._local_name(element.tag) not in {"item", "entry"}:
                    continue
                if len(rows) >= scan_limit:
                    invalid = True
                    break
                rows.append(element)
        except Exception:
            invalid = True
        if invalid:
            raise ProviderError(
                "Federal Reserve News returned an invalid response.",
                category="schema_changed",
                retryable=False,
            ) from None
        items: list[ProviderNewsItem] = []
        rejected: list[RejectedProviderItem] = []
        for element in rows:
            raw_id: str | None = None
            try:
                raw_id = self._element_provider_id(element)
                item = self._item(element, category=category, fetched_at=fetched_at)
            except Exception:
                safe_fields = {"provider_item_id": raw_id} if raw_id is not None else {}
                rejected.append(
                    RejectedProviderItem(
                        provider=self.name,
                        provider_item_id=raw_id,
                        reason="invalid_provider_item",
                        safe_fields=safe_fields,
                    )
                )
                continue
            if item.published_at < since or item.published_at > until:
                continue
            assert item.provider_item_id is not None
            if item.provider_item_id in seen_ids:
                continue
            seen_ids.add(item.provider_item_id)
            items.append(item)
            if len(items) >= entry_limit:
                break
        return items, rejected

    def _fetch_feeds(
        self,
        request: NewsFetchRequest,
        feeds: tuple[tuple[str, str], ...],
    ) -> NewsFetchPage:
        validators = self._cursor(request.cursor)
        fetched_at = self._clock().astimezone(UTC)
        items: list[ProviderNewsItem] = []
        rejected: list[RejectedProviderItem] = []
        seen_ids: set[str] = set()
        failures: list[ProviderError] = []
        completed_feeds = 0
        for category, url in feeds:
            previous = validators[category]
            headers: dict[str, str] = {}
            if previous["etag"] is not None:
                headers["If-None-Match"] = previous["etag"]
            if previous["last_modified"] is not None:
                headers["If-Modified-Since"] = previous["last_modified"]
            try:
                response = self._get_text_response(url, headers)
            except ProviderError as error:
                failures.append(error)
                safe_category = (
                    error.category
                    if error.category
                    in {
                        "authentication",
                        "invalid_response",
                        "rate_limited",
                        "schema_changed",
                        "unavailable",
                    }
                    else "provider_error"
                )
                safe_fields: dict[str, str | int] = {"reason_code": safe_category}
                if (
                    isinstance(error.status_code, int)
                    and not isinstance(error.status_code, bool)
                    and 100 <= error.status_code <= 599
                ):
                    safe_fields["status_code"] = error.status_code
                rejected.append(
                    RejectedProviderItem(
                        provider=self.name,
                        provider_item_id=category,
                        reason="provider_subset_unavailable",
                        safe_fields=safe_fields,
                    )
                )
                continue
            completed_feeds += 1
            if response.status_code == 304:
                continue
            validators[category] = {
                "etag": self._validator(response.etag),
                "last_modified": self._validator(response.last_modified),
            }
            mapped, quarantined = self._parse_feed(
                response.text,
                category=category,
                fetched_at=fetched_at,
                seen_ids=seen_ids,
                since=request.since,
                until=request.until,
                entry_limit=min(request.limit, _MAX_FEED_ENTRIES),
            )
            items.extend(mapped)
            rejected.extend(quarantined)
        if completed_feeds == 0 and failures:
            error = failures[0]
            raise ProviderError(
                "Federal Reserve News request failed.",
                category=error.category,
                retryable=error.retryable,
                status_code=error.status_code,
                retry_after_seconds=error.retry_after_seconds,
                consumed_requests=len(feeds),
            ) from None
        return NewsFetchPage(
            tuple(items),
            self._encode_cursor(request.until, validators),
            len(feeds),
            True,
            tuple(rejected),
        )

    def fetch(self, request: NewsFetchRequest) -> NewsFetchPage:
        return self._fetch_feeds(request, self._feeds)

    def probe(self) -> NewsProviderProbe:
        now = self._clock().astimezone(UTC)
        request = NewsFetchRequest(
            since=now - timedelta(days=1),
            until=now,
            universe=(),
            cursor=None,
            limit=1,
            scope="all",
        )
        failure: ProviderError | None = None
        try:
            self._fetch_feeds(request, self._feeds[:1])
        except ProviderError as error:
            failure = error
        if failure is None:
            return NewsProviderProbe(self.name, True, NewsProviderState.HEALTHY, self.capabilities)
        if failure.status_code in {401, 403} or failure.category == "authentication":
            state = NewsProviderState.UNAVAILABLE
            message = "Federal Reserve News access is unavailable."
        elif (
            failure.status_code == 429
            or failure.retryable
            or (failure.status_code is not None and 500 <= failure.status_code <= 599)
        ):
            state = NewsProviderState.DEGRADED
            message = "Federal Reserve News is temporarily unavailable."
        else:
            state = NewsProviderState.UNAVAILABLE
            message = "Federal Reserve News returned an invalid response."
        return NewsProviderProbe(self.name, True, state, self.capabilities, message)
