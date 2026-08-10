from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Literal
from urllib.parse import unquote, urlsplit

import httpx

from us_stock_quant.application.news_ports import NewsProvider
from us_stock_quant.domain.news import (
    NewsProviderCapabilities,
    NewsProviderProbe,
    NewsProviderState,
)
from us_stock_quant.infrastructure.provider_errors import ProviderError

MAX_RESPONSE_BYTES = 5 * 1024 * 1024
MAX_RETRY_AFTER_SECONDS = 86_400.0
_UNSAFE_VALIDATOR = re.compile(
    r"(?:\?|(?:bearer|authorization)(?:\s|:|=|$)|"
    r"(?:api[_-]?key|apikey|secret|token)\s*[:=])",
    re.IGNORECASE,
)
_HTTP_AUTHORITY = re.compile(r"https?://[^\s/\"'<>]{1,256}", re.IGNORECASE)

PROVIDER_DISPLAY_ORDER = (
    "alpaca",
    "sec",
    "finnhub",
    "marketaux",
    "alpha_vantage",
    "gdelt",
    "yahoo",
    "federal_reserve",
    "openfda",
)

NEWS_PROVIDER_CAPABILITIES: dict[str, NewsProviderCapabilities] = {
    "alpaca": NewsProviderCapabilities(
        market_wide=True,
        symbol_scoped=True,
        supports_cursor=True,
        streaming=True,
    ),
    "sec": NewsProviderCapabilities(
        market_wide=True,
        symbol_scoped=True,
        official=True,
        supports_cursor=True,
    ),
    "finnhub": NewsProviderCapabilities(
        market_wide=False,
        symbol_scoped=True,
        supports_cursor=True,
    ),
    "marketaux": NewsProviderCapabilities(
        market_wide=True,
        symbol_scoped=True,
        supports_cursor=True,
    ),
    "alpha_vantage": NewsProviderCapabilities(market_wide=True, symbol_scoped=True),
    "gdelt": NewsProviderCapabilities(market_wide=True, symbol_scoped=False, no_sla=True),
    "yahoo": NewsProviderCapabilities(market_wide=False, symbol_scoped=True, no_sla=True),
    "federal_reserve": NewsProviderCapabilities(
        market_wide=True,
        symbol_scoped=False,
        official=True,
        supports_cursor=True,
    ),
    "openfda": NewsProviderCapabilities(
        market_wide=True,
        symbol_scoped=False,
        official=True,
        supports_cursor=True,
    ),
}


def sanitize_http_validator(value: str | None) -> str | None:
    if value is None or not (normalized := value.strip()) or len(normalized) > 256:
        return None
    decoded = normalized
    stable = False
    for _ in range(4):
        candidate = unquote(decoded)
        if candidate == decoded:
            stable = True
            break
        decoded = candidate
    if not stable and unquote(decoded) != decoded:
        return None
    if any(ord(character) < 32 or ord(character) == 127 for character in decoded):
        return None
    if _UNSAFE_VALIDATOR.search(decoded):
        return None
    for match in _HTTP_AUTHORITY.finditer(decoded):
        try:
            parsed = urlsplit(match.group(0))
        except (TypeError, ValueError, OverflowError, OSError):
            return None
        if (
            parsed.username is not None
            or parsed.password is not None
            or "@" in unquote(parsed.netloc)
        ):
            return None
    return normalized


def sanitize_provider_error(
    url: str,
    *,
    status_code: int | None = None,
    body: str | bytes | None = None,
) -> dict[str, str | int | bool]:
    del url, body
    if status_code == 401:
        category, retryable = "authentication", False
    elif status_code == 403:
        category, retryable = "unavailable", False
    elif status_code == 429:
        category, retryable = "rate_limited", True
    elif status_code is None or 500 <= status_code <= 599:
        category, retryable = "unavailable", True
    else:
        category, retryable = "invalid_response", False
    result: dict[str, str | int | bool] = {"category": category}
    if status_code is not None:
        result["status_code"] = status_code
    result["retryable"] = retryable
    return result


def parse_retry_after(value: str | None, *, now: datetime | None = None) -> float | None:
    if value is None or not value.strip():
        return None
    candidate = value.strip()
    try:
        seconds = float(candidate)
    except ValueError:
        try:
            retry_at = parsedate_to_datetime(candidate)
        except (TypeError, ValueError, OverflowError):
            return None
        if retry_at.tzinfo is None:
            retry_at = retry_at.replace(tzinfo=UTC)
        current = now or datetime.now(UTC)
        if current.tzinfo is None:
            current = current.replace(tzinfo=UTC)
        seconds = max(0.0, (retry_at.astimezone(UTC) - current.astimezone(UTC)).total_seconds())
    if not math.isfinite(seconds) or seconds < 0:
        return None
    return min(seconds, MAX_RETRY_AFTER_SECONDS)


@dataclass(frozen=True, slots=True)
class BudgetDecision:
    allowed: bool
    reason: str | None
    remaining: int


@dataclass(frozen=True, slots=True)
class NewsTextResponse:
    status_code: int
    text: str
    etag: str | None
    last_modified: str | None


@dataclass(frozen=True, slots=True)
class ProviderBudgetPolicy:
    provider: str
    window: Literal["per_run", "daily", "per_second"]
    cap: int

    def __post_init__(self) -> None:
        if not isinstance(self.provider, str) or not self.provider.strip():
            raise ValueError("provider must be nonblank")
        if self.window not in {"per_run", "daily", "per_second"}:
            raise ValueError("window is invalid")
        if isinstance(self.cap, bool) or not isinstance(self.cap, int) or self.cap <= 0:
            raise ValueError("cap must be a positive integer")
        object.__setattr__(self, "provider", self.provider.strip())

    @classmethod
    def per_run(cls, provider: str, cap: int) -> ProviderBudgetPolicy:
        return cls(provider, "per_run", cap)

    @classmethod
    def daily(cls, provider: str, cap: int) -> ProviderBudgetPolicy:
        return cls(provider, "daily", cap)

    @classmethod
    def per_second(cls, provider: str, cap: int) -> ProviderBudgetPolicy:
        return cls(provider, "per_second", cap)

    def allow(self, used: int, requested: int = 1) -> BudgetDecision:
        if isinstance(used, bool) or not isinstance(used, int) or used < 0:
            raise ValueError("used must be a nonnegative integer")
        if isinstance(requested, bool) or not isinstance(requested, int) or requested <= 0:
            raise ValueError("requested must be a positive integer")
        allowed = used + requested <= self.cap
        remaining = max(0, self.cap - used - requested) if allowed else max(0, self.cap - used)
        return BudgetDecision(
            allowed=allowed,
            reason=None if allowed else f"{self.window}_budget_exhausted",
            remaining=remaining,
        )


DEFAULT_POLICIES = {
    "alpaca": ProviderBudgetPolicy.per_run("alpaca", cap=20),
    "sec": ProviderBudgetPolicy.per_second("sec", cap=8),
    "finnhub": ProviderBudgetPolicy.per_run("finnhub", cap=20),
    "marketaux": ProviderBudgetPolicy.daily("marketaux", cap=64),
    "alpha_vantage": ProviderBudgetPolicy.daily("alpha_vantage", cap=8),
    "gdelt": ProviderBudgetPolicy.per_run("gdelt", cap=4),
    "yahoo": ProviderBudgetPolicy.per_run("yahoo", cap=10),
    "federal_reserve": ProviderBudgetPolicy.per_run("federal_reserve", cap=12),
    "openfda": ProviderBudgetPolicy.per_run("openfda", cap=4),
}


class NewsHttpClient:
    def __init__(self, provider: str, *, client: httpx.Client | None = None) -> None:
        if not provider.strip():
            raise ValueError("provider must be nonblank")
        self.provider = provider.strip()
        self._client = client or httpx.Client(timeout=15.0, follow_redirects=True)

    @staticmethod
    def _content_type(response: httpx.Response) -> str | None:
        value = response.headers.get("content-type")
        if value is None:
            return None
        media_type = value.split(";", 1)[0].strip().lower()
        return media_type or None

    @staticmethod
    def _matches_content_type(media_type: str | None, accepted: Sequence[str]) -> bool:
        if media_type is None:
            return False
        for raw in accepted:
            expected = raw.strip().lower()
            if "*" in expected:
                prefix, suffix = expected.split("*", 1)
                if media_type.startswith(prefix) and media_type.endswith(suffix):
                    return True
            elif media_type == expected:
                return True
        return False

    @staticmethod
    def _validator(value: str | None) -> str | None:
        return sanitize_http_validator(value)

    @staticmethod
    def _read(response: httpx.Response) -> bytes:
        content_length = response.headers.get("content-length")
        if content_length is not None:
            try:
                if int(content_length) > MAX_RESPONSE_BYTES:
                    raise ProviderError(
                        "news provider returned an invalid response",
                        category="invalid_response",
                        retryable=False,
                        status_code=response.status_code,
                    )
            except ValueError:
                pass
        chunks: list[bytes] = []
        size = 0
        for chunk in response.iter_bytes():
            size += len(chunk)
            if size > MAX_RESPONSE_BYTES:
                raise ProviderError(
                    "news provider returned an invalid response",
                    category="invalid_response",
                    retryable=False,
                    status_code=response.status_code,
                )
            chunks.append(chunk)
        return b"".join(chunks)

    @staticmethod
    def _decode(response: httpx.Response, content: bytes) -> str:
        try:
            return content.decode(response.encoding or "utf-8")
        except Exception:
            pass
        raise ProviderError(
            "news provider returned an invalid response",
            category="invalid_response",
            retryable=False,
            status_code=response.status_code,
        )

    @staticmethod
    def _raise_for_status(response: httpx.Response) -> None:
        if response.status_code < 400:
            return
        safe = sanitize_provider_error(str(response.request.url), status_code=response.status_code)
        retry_after = (
            parse_retry_after(response.headers.get("retry-after"))
            if response.status_code in {429, 503}
            else None
        )
        raise ProviderError(
            "news provider request failed",
            category=str(safe["category"]),
            retryable=bool(safe["retryable"]),
            status_code=response.status_code,
            retry_after_seconds=retry_after,
        )

    def _get(
        self,
        url: str,
        *,
        params: Mapping[str, object] | None,
        headers: Mapping[str, str] | None,
        accepted_content_types: Sequence[str],
        allow_not_modified: bool = False,
    ) -> tuple[httpx.Response, bytes]:
        category, retryable = "invalid_response", False
        try:
            with self._client.stream("GET", url, params=params, headers=headers) as response:
                if response.status_code == 304:
                    if allow_not_modified:
                        return response, b""
                    raise ProviderError(
                        "news provider returned an invalid response",
                        category="invalid_response",
                        retryable=False,
                        status_code=response.status_code,
                    )
                self._raise_for_status(response)
                media_type = self._content_type(response)
                if not self._matches_content_type(media_type, accepted_content_types):
                    raise ProviderError(
                        "news provider returned an invalid response",
                        category="invalid_response",
                        retryable=False,
                        status_code=response.status_code,
                    )
                return response, self._read(response)
        except ProviderError:
            raise
        except httpx.TransportError:
            category, retryable = "unavailable", True
        except Exception:
            pass
        raise ProviderError(
            "news provider request failed",
            category=category,
            retryable=retryable,
        )

    def get_json(
        self,
        url: str,
        *,
        params: Mapping[str, object] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> object:
        response, content = self._get(
            url,
            params=params,
            headers=headers,
            accepted_content_types=("application/json", "application/*+json"),
        )
        decoded = self._decode(response, content)
        try:
            return json.loads(decoded)
        except Exception:
            pass
        raise ProviderError(
            "news provider returned an invalid response",
            category="invalid_response",
            retryable=False,
            status_code=response.status_code,
        )

    def get_text(
        self,
        url: str,
        *,
        params: Mapping[str, object] | None = None,
        headers: Mapping[str, str] | None = None,
        accepted_content_types: Sequence[str] = (),
    ) -> str:
        return self.get_text_response(
            url,
            params=params,
            headers=headers,
            accepted_content_types=accepted_content_types,
        ).text

    def get_text_response(
        self,
        url: str,
        *,
        params: Mapping[str, object] | None = None,
        headers: Mapping[str, str] | None = None,
        accepted_content_types: Sequence[str] = (),
        allow_not_modified: bool = False,
    ) -> NewsTextResponse:
        response, content = self._get(
            url,
            params=params,
            headers=headers,
            accepted_content_types=(
                "text/*",
                "application/xml",
                "application/atom+xml",
                "application/rss+xml",
                *accepted_content_types,
            ),
            allow_not_modified=allow_not_modified,
        )
        return NewsTextResponse(
            status_code=response.status_code,
            text="" if response.status_code == 304 else self._decode(response, content),
            etag=self._validator(response.headers.get("etag")),
            last_modified=self._validator(response.headers.get("last-modified")),
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> NewsHttpClient:
        return self

    def __exit__(self, exc_type: object, exc_value: object, traceback: object) -> None:
        del exc_type, exc_value, traceback
        self.close()


class NewsProviderRegistry:
    def __init__(self, providers: Sequence[NewsProvider] = ()) -> None:
        configured: dict[str, NewsProvider] = {}
        for provider in providers:
            name = provider.name
            if name not in NEWS_PROVIDER_CAPABILITIES:
                raise ValueError(f"unknown news provider: {name}")
            if name in configured:
                raise ValueError(f"duplicate news provider: {name}")
            if provider.capabilities != NEWS_PROVIDER_CAPABILITIES[name]:
                raise ValueError(f"news provider capabilities do not match registry: {name}")
            configured[name] = provider
        self._providers = configured

    def names(self) -> tuple[str, ...]:
        return PROVIDER_DISPLAY_ORDER

    def get(self, name: str) -> NewsProvider | None:
        return self._providers.get(name)

    def configured_providers(self) -> tuple[NewsProvider, ...]:
        return tuple(
            provider
            for name in PROVIDER_DISPLAY_ORDER
            if (provider := self._providers.get(name)) is not None
        )

    def selected(self, names: Sequence[str]) -> tuple[tuple[str, NewsProvider | None], ...]:
        return tuple((name, self._providers.get(name)) for name in names)

    def probes(self) -> tuple[NewsProviderProbe, ...]:
        probes: list[NewsProviderProbe] = []
        for name in PROVIDER_DISPLAY_ORDER:
            capabilities = NEWS_PROVIDER_CAPABILITIES[name]
            provider = self._providers.get(name)
            if provider is None:
                probes.append(
                    NewsProviderProbe(
                        provider=name,
                        configured=False,
                        state=NewsProviderState.UNCONFIGURED,
                        capabilities=capabilities,
                    )
                )
                continue
            probe = provider.probe()
            if probe.provider != name:
                raise ValueError(f"news provider probe provider mismatch: {name}")
            if probe.capabilities != capabilities:
                raise ValueError(f"news provider probe capabilities mismatch: {name}")
            probes.append(probe)
        return tuple(probes)
