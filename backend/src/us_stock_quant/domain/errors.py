from __future__ import annotations

from typing import Any


class DomainError(Exception):
    code = "domain_error"

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or {}


class DomainValidationError(DomainError):
    code = "validation_error"


class InsufficientDataError(DomainError):
    code = "insufficient_data"


class ModeMismatchError(DomainError):
    code = "mode_mismatch"


class StaleDataError(DomainError):
    code = "stale_data"
