from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from us_stock_quant.domain.signals import canonical_checksum

DataPurpose = Literal["live_decision", "historical_backtest"]
DataPermission = Literal[
    "live_decision",
    "historical_backtest",
    "raw_storage",
    "derived_storage",
]

_PURPOSES = frozenset({"live_decision", "historical_backtest"})
_PERMISSIONS = frozenset(
    {
        "live_decision",
        "historical_backtest",
        "raw_storage",
        "derived_storage",
    }
)


def _aware(value: datetime, field: str) -> datetime:
    if type(value) is not datetime or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field} is invalid")
    return value.astimezone(UTC)


def _sha(value: str, field: str) -> str:
    if (
        type(value) is not str
        or len(value) != 64
        or any(character not in "0123456789abcdef" for character in value)
    ):
        raise ValueError(f"{field} is invalid")
    return value


def _identifier(value: str, field: str) -> str:
    if type(value) is not str or not value or value.strip() != value:
        raise ValueError(f"{field} is invalid")
    return value


@dataclass(frozen=True, slots=True)
class DataUsageGrant:
    provider: str
    dataset: str
    license_attestation_id: str
    permissions: tuple[DataPermission, ...]
    expires_at: datetime
    checksum: str

    @classmethod
    def create(
        cls,
        *,
        provider: str,
        dataset: str,
        license_attestation_id: str,
        permissions: tuple[DataPermission, ...],
        expires_at: datetime,
    ) -> DataUsageGrant:
        if type(permissions) is not tuple:
            raise ValueError("data usage grant is invalid")
        normalized = tuple(sorted(set(permissions)))
        if not normalized or not set(normalized) <= _PERMISSIONS:
            raise ValueError("data usage grant is invalid")

        normalized_provider = _identifier(provider, "provider")
        normalized_dataset = _identifier(dataset, "dataset")
        attestation = _sha(license_attestation_id, "attestation")
        expiry = _aware(expires_at, "grant expiry")
        payload = {
            "provider": normalized_provider,
            "dataset": normalized_dataset,
            "license_attestation_id": attestation,
            "permissions": list(normalized),
            "expires_at": expiry,
        }
        return cls(
            normalized_provider,
            normalized_dataset,
            attestation,
            normalized,
            expiry,
            canonical_checksum(payload),
        )


@dataclass(frozen=True, slots=True)
class SourceEvidence:
    grant: DataUsageGrant
    purpose: DataPurpose
    evidence_ids: tuple[str, ...]
    row_count: int
    latest_available_at: datetime
    content_checksum: str
    checksum: str

    @classmethod
    def create(
        cls,
        *,
        grant: DataUsageGrant,
        purpose: DataPurpose,
        evidence_ids: tuple[str, ...],
        row_count: int,
        latest_available_at: datetime,
        content_checksum: str,
    ) -> SourceEvidence:
        if purpose not in _PURPOSES or purpose not in grant.permissions:
            raise ValueError("data purpose is not permitted")
        if type(evidence_ids) is not tuple:
            raise ValueError("source evidence is invalid")
        identities = tuple(sorted({_sha(value, "evidence identity") for value in evidence_ids}))
        empty_event_result = grant.dataset == "us_equity_corporate_actions" and row_count == 0
        if (
            not identities
            or type(row_count) is not int
            or row_count < 0
            or (row_count == 0 and not empty_event_result)
        ):
            raise ValueError("source evidence is invalid")

        available = _aware(latest_available_at, "latest available time")
        content = _sha(content_checksum, "source content")
        payload = {
            "grant_checksum": grant.checksum,
            "purpose": purpose,
            "evidence_ids": list(identities),
            "row_count": row_count,
            "latest_available_at": available,
            "content_checksum": content,
        }
        return cls(
            grant,
            purpose,
            identities,
            row_count,
            available,
            content,
            canonical_checksum(payload),
        )


@dataclass(frozen=True, slots=True)
class DataAuthorityManifest:
    schema_version: int
    purpose: DataPurpose
    as_of: datetime
    universe_checksum: str
    sources: tuple[SourceEvidence, ...]
    exclusions: tuple[tuple[str, str], ...]
    checksum: str

    @classmethod
    def create(
        cls,
        *,
        purpose: DataPurpose,
        as_of: datetime,
        universe_checksum: str,
        sources: tuple[SourceEvidence, ...],
        exclusions: tuple[tuple[str, str], ...],
    ) -> DataAuthorityManifest:
        if purpose not in _PURPOSES:
            raise ValueError("manifest purpose is invalid")
        observed = _aware(as_of, "manifest as-of")
        if type(sources) is not tuple:
            raise ValueError("manifest sources are invalid")
        ordered_sources = tuple(
            sorted(
                sources,
                key=lambda item: (item.grant.provider, item.grant.dataset),
            )
        )
        identities = [(item.grant.provider, item.grant.dataset) for item in ordered_sources]
        if not ordered_sources or len(identities) != len(set(identities)):
            raise ValueError("manifest sources are invalid")
        if any(item.purpose != purpose for item in ordered_sources):
            raise ValueError("source purpose does not match manifest purpose")
        if any(item.grant.expires_at <= observed for item in ordered_sources):
            raise ValueError("data usage grant is expired")
        if any(item.latest_available_at > observed for item in ordered_sources):
            raise ValueError("source evidence is unavailable at manifest as-of")

        if type(exclusions) is not tuple or any(
            type(item) is not tuple
            or len(item) != 2
            or any(type(value) is not str or not value for value in item)
            for item in exclusions
        ):
            raise ValueError("manifest exclusions are invalid")
        ordered_exclusions = tuple(sorted(set(exclusions)))
        universe = _sha(universe_checksum, "universe checksum")
        payload = {
            "schema_version": 1,
            "purpose": purpose,
            "as_of": observed,
            "universe_checksum": universe,
            "source_checksums": [item.checksum for item in ordered_sources],
            "exclusions": [list(item) for item in ordered_exclusions],
        }
        return cls(
            1,
            purpose,
            observed,
            universe,
            ordered_sources,
            ordered_exclusions,
            canonical_checksum(payload),
        )
