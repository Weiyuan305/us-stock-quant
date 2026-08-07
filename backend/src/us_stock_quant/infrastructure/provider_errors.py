from __future__ import annotations


class ProviderError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        category: str = "unavailable",
        retryable: bool,
        status_code: int | None = None,
    ) -> None:
        super().__init__(message)
        self.category = category
        self.retryable = retryable
        self.status_code = status_code
