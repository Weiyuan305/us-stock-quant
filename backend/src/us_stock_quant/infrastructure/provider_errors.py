from __future__ import annotations

import re

_SOURCE_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{0,127}$")


def _valid_source(provider: str | None, dataset: str | None) -> bool:
    if provider is None or dataset is None:
        return provider is None and dataset is None
    return _SOURCE_ID.fullmatch(provider) is not None and _SOURCE_ID.fullmatch(dataset) is not None


class ProviderError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        category: str = "unavailable",
        retryable: bool,
        status_code: int | None = None,
        retry_after_seconds: float | None = None,
        consumed_requests: int = 0,
        provider: str | None = None,
        dataset: str | None = None,
    ) -> None:
        if (
            isinstance(consumed_requests, bool)
            or not isinstance(consumed_requests, int)
            or consumed_requests < 0
        ):
            raise ValueError("consumed_requests must be a nonnegative integer")
        if not _valid_source(provider, dataset):
            raise ValueError("provider error source is invalid")
        super().__init__(message)
        self.category = category
        self.retryable = retryable
        self.status_code = status_code
        self.retry_after_seconds = retry_after_seconds
        self.consumed_requests = consumed_requests
        self.provider = provider
        self.dataset = dataset

    def with_consumed_requests(self, consumed_requests: int) -> ProviderError:
        return ProviderError(
            str(self),
            category=self.category,
            retryable=self.retryable,
            status_code=self.status_code,
            retry_after_seconds=self.retry_after_seconds,
            consumed_requests=consumed_requests,
            provider=self.provider,
            dataset=self.dataset,
        )
