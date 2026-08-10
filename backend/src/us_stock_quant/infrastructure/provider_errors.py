from __future__ import annotations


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
    ) -> None:
        if (
            isinstance(consumed_requests, bool)
            or not isinstance(consumed_requests, int)
            or consumed_requests < 0
        ):
            raise ValueError("consumed_requests must be a nonnegative integer")
        super().__init__(message)
        self.category = category
        self.retryable = retryable
        self.status_code = status_code
        self.retry_after_seconds = retry_after_seconds
        self.consumed_requests = consumed_requests

    def with_consumed_requests(self, consumed_requests: int) -> ProviderError:
        return ProviderError(
            str(self),
            category=self.category,
            retryable=self.retryable,
            status_code=self.status_code,
            retry_after_seconds=self.retry_after_seconds,
            consumed_requests=consumed_requests,
        )
