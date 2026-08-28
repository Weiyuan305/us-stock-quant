from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from types import MappingProxyType
from typing import Literal

from us_stock_quant.domain.signals import canonical_checksum

AuthorityReasonCode = Literal[
    "license_missing",
    "reauthorization_required",
    "rate_limited",
    "bootstrap_in_progress",
    "provider_unavailable",
    "schema_changed",
    "evidence_mismatch",
    "point_in_time_incomplete",
]
BootstrapState = Literal[
    "queued",
    "fetching_primary",
    "fetching_secondary",
    "reconciling",
    "ready",
    "rate_limited",
    "retryable_failed",
    "blocked",
]
ReadinessState = Literal["ready", "partial", "blocked", "bootstrap_in_progress"]
ReconciliationOutcome = Literal["passed", "evidence_mismatch"]

_AUTHORITY_REASON_CODES = frozenset(
    {
        "license_missing",
        "reauthorization_required",
        "rate_limited",
        "bootstrap_in_progress",
        "provider_unavailable",
        "schema_changed",
        "evidence_mismatch",
        "point_in_time_incomplete",
    }
)
_READINESS_STATES = frozenset({"ready", "partial", "blocked", "bootstrap_in_progress"})
_RECONCILIATION_OUTCOMES = frozenset({"passed", "evidence_mismatch"})
_SYMBOL_PATTERN = re.compile(r"^[A-Z][A-Z0-9-]{0,14}$")
_SENSITIVE_PARAMETER_PARTS = (
    "api_key",
    "apikey",
    "authorization",
    "password",
    "secret",
    "token",
)


def _aware(value: datetime, field: str) -> datetime:
    if type(value) is not datetime or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field} is invalid")
    return value.astimezone(UTC)


def _date(value: date, field: str) -> date:
    if type(value) is not date:
        raise ValueError(f"{field} is invalid")
    return value


def _sha(value: str, field: str) -> str:
    if (
        type(value) is not str
        or len(value) != 64
        or any(character not in "0123456789abcdef" for character in value)
    ):
        raise ValueError(f"{field} is invalid")
    return value


def _identifier(value: str, field: str) -> str:
    if (
        type(value) is not str
        or not value
        or value.strip() != value
        or any(character.isspace() or ord(character) < 32 for character in value)
    ):
        raise ValueError(f"{field} is invalid")
    return value


def _text(value: str, field: str) -> str:
    if (
        type(value) is not str
        or not value
        or value.strip() != value
        or any(ord(character) < 32 for character in value)
    ):
        raise ValueError(f"{field} is invalid")
    return value


def _symbol(value: str) -> str:
    if type(value) is not str:
        raise ValueError("symbol is invalid")
    normalized = value.strip().upper().replace(".", "-")
    if not _SYMBOL_PATTERN.fullmatch(normalized):
        raise ValueError("symbol is invalid")
    return normalized


def _non_negative_integer(value: int, field: str) -> int:
    if isinstance(value, bool) or type(value) is not int or value < 0:
        raise ValueError(f"{field} is invalid")
    return value


def _positive_integer(value: int, field: str) -> int:
    if isinstance(value, bool) or type(value) is not int or value <= 0:
        raise ValueError(f"{field} is invalid")
    return value


def _reason(value: str) -> AuthorityReasonCode:
    if value not in _AUTHORITY_REASON_CODES:
        raise ValueError("authority reason is invalid")
    return value  # type: ignore[return-value]


def _parameters(value: Mapping[str, str]) -> dict[str, str]:
    if not isinstance(value, Mapping):
        raise ValueError("bootstrap task is invalid")
    normalized: dict[str, str] = {}
    for key, item in value.items():
        normalized_key = _identifier(key, "bootstrap parameter").lower()
        if any(part in normalized_key for part in _SENSITIVE_PARAMETER_PARTS):
            raise ValueError("bootstrap task is invalid")
        if type(item) is not str or not item or item.strip() != item:
            raise ValueError("bootstrap task is invalid")
        normalized[normalized_key] = item
    return dict(sorted(normalized.items()))


def _float_mapping(
    value: Mapping[str, float],
    *,
    fields: tuple[str, ...],
    field: str,
) -> dict[str, float]:
    if not isinstance(value, Mapping) or set(value) != set(fields):
        raise ValueError("reconciliation evidence is invalid")
    result: dict[str, float] = {}
    for key in fields:
        item = value[key]
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            raise ValueError("reconciliation evidence is invalid")
        normalized = float(item)
        if not math.isfinite(normalized) or normalized < 0:
            raise ValueError("reconciliation evidence is invalid")
        result[key] = normalized
    if not result:
        raise ValueError(f"{field} is invalid")
    return result


@dataclass(frozen=True, slots=True)
class BootstrapTask:
    id: str
    provider: str
    dataset: str
    symbol: str
    start: date
    end: date
    parameters: Mapping[str, str]
    priority: int
    credit_cost: int
    request_checksum: str
    created_at: datetime

    @classmethod
    def create(
        cls,
        *,
        provider: str,
        dataset: str,
        symbol: str,
        start: date,
        end: date,
        parameters: Mapping[str, str],
        priority: int,
        credit_cost: int,
        created_at: datetime,
    ) -> BootstrapTask:
        try:
            normalized_provider = _identifier(provider, "provider")
            normalized_dataset = _identifier(dataset, "dataset")
            normalized_symbol = _symbol(symbol)
            coverage_start = _date(start, "coverage start")
            coverage_end = _date(end, "coverage end")
            normalized_parameters = _parameters(parameters)
            normalized_priority = _non_negative_integer(priority, "priority")
            normalized_credit_cost = _positive_integer(credit_cost, "credit cost")
            normalized_created_at = _aware(created_at, "task creation time")
        except ValueError as error:
            raise ValueError("bootstrap task is invalid") from error
        if coverage_start > coverage_end:
            raise ValueError("bootstrap task is invalid")
        payload = {
            "provider": normalized_provider,
            "dataset": normalized_dataset,
            "symbol": normalized_symbol,
            "start": coverage_start,
            "end": coverage_end,
            "parameters": normalized_parameters,
            "parser_contract": "free-authority-v1",
        }
        request_checksum = canonical_checksum(payload)
        return cls(
            request_checksum,
            normalized_provider,
            normalized_dataset,
            normalized_symbol,
            coverage_start,
            coverage_end,
            MappingProxyType(normalized_parameters),
            normalized_priority,
            normalized_credit_cost,
            request_checksum,
            normalized_created_at,
        )


@dataclass(frozen=True, slots=True)
class SourceReceipt:
    id: str
    provider: str
    dataset: str
    symbol: str
    request_checksum: str
    received_at: datetime
    available_at: datetime
    coverage_start: date
    coverage_end: date
    raw_sha256: str
    normalized_sha256: str
    parser_version: str
    license_ref: str
    row_count: int
    checksum: str

    @classmethod
    def create(
        cls,
        *,
        task: BootstrapTask,
        received_at: datetime,
        available_at: datetime,
        raw_sha256: str,
        normalized_sha256: str,
        parser_version: str,
        license_ref: str,
        row_count: int,
    ) -> SourceReceipt:
        if type(task) is not BootstrapTask:
            raise ValueError("source receipt is invalid")
        try:
            received = _aware(received_at, "receipt time")
            available = _aware(available_at, "available time")
            raw = _sha(raw_sha256, "raw checksum")
            normalized = _sha(normalized_sha256, "normalized checksum")
            parser = _identifier(parser_version, "parser version")
            license_checksum = _sha(license_ref, "license reference")
            rows = _non_negative_integer(row_count, "row count")
        except ValueError as error:
            raise ValueError("source receipt is invalid") from error
        if available > received or (rows == 0 and task.dataset != "us_equity_corporate_actions"):
            raise ValueError("source receipt is invalid")
        payload = {
            "provider": task.provider,
            "dataset": task.dataset,
            "symbol": task.symbol,
            "request_checksum": task.request_checksum,
            "received_at": received,
            "available_at": available,
            "coverage_start": task.start,
            "coverage_end": task.end,
            "raw_sha256": raw,
            "normalized_sha256": normalized,
            "parser_version": parser,
            "license_ref": license_checksum,
            "row_count": rows,
        }
        checksum = canonical_checksum(payload)
        return cls(
            checksum,
            task.provider,
            task.dataset,
            task.symbol,
            task.request_checksum,
            received,
            available,
            task.start,
            task.end,
            raw,
            normalized,
            parser,
            license_checksum,
            rows,
            checksum,
        )


@dataclass(frozen=True, slots=True)
class ReconciliationEvidence:
    primary_receipt_id: str
    secondary_receipt_id: str
    fields: tuple[str, ...]
    tolerance: Mapping[str, float]
    maxima: Mapping[str, float]
    outcome: ReconciliationOutcome
    checksum: str

    @classmethod
    def create(
        cls,
        *,
        primary_receipt_id: str,
        secondary_receipt_id: str,
        fields: tuple[str, ...],
        tolerance: Mapping[str, float],
        maxima: Mapping[str, float],
        outcome: ReconciliationOutcome,
    ) -> ReconciliationEvidence:
        try:
            primary = _sha(primary_receipt_id, "primary receipt")
            secondary = _sha(secondary_receipt_id, "secondary receipt")
        except ValueError as error:
            raise ValueError("reconciliation evidence is invalid") from error
        if primary == secondary or type(fields) is not tuple:
            raise ValueError("reconciliation evidence is invalid")
        try:
            normalized_fields = tuple(sorted({_identifier(item, "field") for item in fields}))
            normalized_tolerance = _float_mapping(
                tolerance,
                fields=normalized_fields,
                field="tolerance",
            )
            normalized_maxima = _float_mapping(
                maxima,
                fields=normalized_fields,
                field="maxima",
            )
        except ValueError as error:
            raise ValueError("reconciliation evidence is invalid") from error
        if not normalized_fields or outcome not in _RECONCILIATION_OUTCOMES:
            raise ValueError("reconciliation evidence is invalid")
        mismatch = any(
            normalized_maxima[field] > normalized_tolerance[field]
            for field in normalized_fields
        )
        if (outcome == "passed" and mismatch) or (outcome == "evidence_mismatch" and not mismatch):
            raise ValueError("reconciliation evidence is invalid")
        payload = {
            "primary_receipt_id": primary,
            "secondary_receipt_id": secondary,
            "fields": list(normalized_fields),
            "tolerance": normalized_tolerance,
            "maxima": normalized_maxima,
            "outcome": outcome,
        }
        return cls(
            primary,
            secondary,
            normalized_fields,
            MappingProxyType(normalized_tolerance),
            MappingProxyType(normalized_maxima),
            outcome,
            canonical_checksum(payload),
        )


@dataclass(frozen=True, slots=True)
class UniverseSnapshotEvidence:
    as_of: date
    source_revision: str
    revision_timestamp: datetime
    members_sha256: str
    attribution: str
    license_url: str
    reconstruction_version: str
    checksum: str

    @classmethod
    def create(
        cls,
        *,
        as_of: date,
        source_revision: str,
        revision_timestamp: datetime,
        members_sha256: str,
        attribution: str,
        license_url: str,
        reconstruction_version: str,
    ) -> UniverseSnapshotEvidence:
        try:
            observed = _date(as_of, "universe as-of")
            revision = _identifier(source_revision, "source revision")
            revision_time = _aware(revision_timestamp, "revision time")
            members = _sha(members_sha256, "members checksum")
            normalized_attribution = _text(attribution, "attribution")
            normalized_license = _identifier(license_url, "license URL")
            reconstruction = _identifier(reconstruction_version, "reconstruction version")
        except ValueError as error:
            raise ValueError("universe evidence is invalid") from error
        if not normalized_license.startswith("https://"):
            raise ValueError("universe evidence is invalid")
        payload = {
            "as_of": observed,
            "source_revision": revision,
            "revision_timestamp": revision_time,
            "members_sha256": members,
            "attribution": normalized_attribution,
            "license_url": normalized_license,
            "reconstruction_version": reconstruction,
        }
        return cls(
            observed,
            revision,
            revision_time,
            members,
            normalized_attribution,
            normalized_license,
            reconstruction,
            canonical_checksum(payload),
        )


@dataclass(frozen=True, slots=True)
class AuthorityReadiness:
    state: ReadinessState
    eligible_symbols: tuple[str, ...]
    blocked_symbols: tuple[tuple[str, AuthorityReasonCode], ...]
    completed: int
    total: int
    next_retry_at: datetime | None
    checksum: str

    @classmethod
    def create(
        cls,
        *,
        state: ReadinessState,
        eligible_symbols: tuple[str, ...],
        blocked_symbols: tuple[tuple[str, AuthorityReasonCode], ...],
        completed: int,
        total: int,
        next_retry_at: datetime | None,
    ) -> AuthorityReadiness:
        try:
            if state not in _READINESS_STATES or type(eligible_symbols) is not tuple:
                raise ValueError("readiness state is invalid")
            eligible = tuple(sorted({_symbol(item) for item in eligible_symbols}))
            if type(blocked_symbols) is not tuple:
                raise ValueError("blocked symbols are invalid")
            blocked_values: dict[str, AuthorityReasonCode] = {}
            for item in blocked_symbols:
                if type(item) is not tuple or len(item) != 2:
                    raise ValueError("blocked symbols are invalid")
                symbol = _symbol(item[0])
                reason = _reason(item[1])
                if symbol in blocked_values and blocked_values[symbol] != reason:
                    raise ValueError("blocked symbols are invalid")
                blocked_values[symbol] = reason
            blocked = tuple(sorted(blocked_values.items()))
            normalized_completed = _non_negative_integer(completed, "completed")
            normalized_total = _non_negative_integer(total, "total")
            retry = None if next_retry_at is None else _aware(next_retry_at, "retry time")
        except ValueError as error:
            raise ValueError("authority readiness is invalid") from error
        if (
            normalized_completed > normalized_total
            or set(eligible) & set(blocked_values)
            or (state == "ready" and (blocked or normalized_completed != normalized_total))
            or (state == "bootstrap_in_progress" and normalized_completed >= normalized_total)
        ):
            raise ValueError("authority readiness is invalid")
        payload = {
            "state": state,
            "eligible_symbols": list(eligible),
            "blocked_symbols": [list(item) for item in blocked],
            "completed": normalized_completed,
            "total": normalized_total,
            "next_retry_at": retry,
        }
        return cls(
            state,
            eligible,
            blocked,
            normalized_completed,
            normalized_total,
            retry,
            canonical_checksum(payload),
        )


@dataclass(frozen=True, slots=True)
class BootstrapProgress:
    completed: int
    total: int
    next_retry_at: datetime | None
    blocking_reasons: tuple[AuthorityReasonCode, ...]
    checksum: str

    @classmethod
    def create(
        cls,
        *,
        completed: int,
        total: int,
        next_retry_at: datetime | None,
        blocking_reasons: tuple[AuthorityReasonCode, ...],
    ) -> BootstrapProgress:
        try:
            normalized_completed = _non_negative_integer(completed, "completed")
            normalized_total = _non_negative_integer(total, "total")
            retry = None if next_retry_at is None else _aware(next_retry_at, "retry time")
            if type(blocking_reasons) is not tuple:
                raise ValueError("blocking reasons are invalid")
            reasons = tuple(sorted({_reason(item) for item in blocking_reasons}))
        except ValueError as error:
            raise ValueError("bootstrap progress is invalid") from error
        if (
            normalized_completed > normalized_total
            or ("rate_limited" in reasons and retry is None)
            or (normalized_completed == normalized_total and reasons)
        ):
            raise ValueError("bootstrap progress is invalid")
        payload = {
            "completed": normalized_completed,
            "total": normalized_total,
            "next_retry_at": retry,
            "blocking_reasons": list(reasons),
        }
        return cls(
            normalized_completed,
            normalized_total,
            retry,
            reasons,
            canonical_checksum(payload),
        )


__all__ = [
    "AuthorityReadiness",
    "AuthorityReasonCode",
    "BootstrapProgress",
    "BootstrapState",
    "BootstrapTask",
    "ReconciliationEvidence",
    "SourceReceipt",
    "UniverseSnapshotEvidence",
]
