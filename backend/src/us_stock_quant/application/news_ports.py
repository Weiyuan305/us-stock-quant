from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Protocol

from us_stock_quant.domain.news import (
    NewsAnalysis,
    NewsEventVersion,
    NewsFetchPage,
    NewsFetchRequest,
    NewsProviderCapabilities,
    NewsProviderProbe,
    ProviderNewsItem,
)


class NewsProvider(Protocol):
    name: str
    capabilities: NewsProviderCapabilities

    def probe(self) -> NewsProviderProbe: ...

    def fetch(self, request: NewsFetchRequest) -> NewsFetchPage: ...


class NewsStreamProvider(Protocol):
    name: str

    async def stream(self, *, cursor: str | None) -> AsyncIterator[ProviderNewsItem]: ...


class NewsAnalyzer(Protocol):
    model: str

    def analyze(self, event: NewsEventVersion) -> NewsAnalysis: ...
