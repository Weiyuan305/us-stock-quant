from __future__ import annotations

from typing import Protocol

from us_stock_quant.domain.news import (
    NewsAnalysis,
    NewsEventVersion,
    NewsFetchPage,
    NewsFetchRequest,
    NewsProviderCapabilities,
    NewsProviderProbe,
)


class NewsProvider(Protocol):
    name: str
    capabilities: NewsProviderCapabilities

    def probe(self) -> NewsProviderProbe: ...

    def fetch(self, request: NewsFetchRequest) -> NewsFetchPage: ...


class NewsAnalyzer(Protocol):
    model: str

    def analyze(self, event: NewsEventVersion) -> NewsAnalysis: ...
