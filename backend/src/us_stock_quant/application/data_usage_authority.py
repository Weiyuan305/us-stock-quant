from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from sqlalchemy import select

from us_stock_quant.domain.data_authority import (
    DataPermission,
    DataPurpose,
    DataUsageGrant,
)
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import (
    DataLicenseAttestationORM,
    DataUsageAuthorityORM,
)


def _aware(value: datetime, field: str) -> datetime:
    if type(value) is not datetime or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field} must be timezone-aware")
    return value.astimezone(UTC)


def _db_time(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


class DataUsageAuthorityService:
    def __init__(self, database: Database, *, clock: Callable[[], datetime]) -> None:
        self.database = database
        self.clock = clock

    def register(
        self,
        *,
        provider: str,
        dataset: str,
        license_attestation_id: str,
        permissions: tuple[DataPermission, ...],
    ) -> DataUsageGrant:
        observed = _aware(self.clock(), "data usage authority clock")
        with self.database.session_factory.begin() as session:
            attestation = session.scalar(
                select(DataLicenseAttestationORM).where(
                    DataLicenseAttestationORM.id == license_attestation_id,
                    DataLicenseAttestationORM.provider == provider,
                    DataLicenseAttestationORM.usage_scope == "private_research",
                    DataLicenseAttestationORM.private_research_permitted.is_(True),
                    DataLicenseAttestationORM.expires_at > observed,
                )
            )
            if attestation is None:
                raise LookupError("active license attestation was not found")
            grant = DataUsageGrant.create(
                provider=provider,
                dataset=dataset,
                license_attestation_id=license_attestation_id,
                permissions=permissions,
                expires_at=_db_time(attestation.expires_at),
            )
            existing = session.get(DataUsageAuthorityORM, grant.checksum)
            if existing is None:
                session.add(
                    DataUsageAuthorityORM(
                        id=grant.checksum,
                        provider=grant.provider,
                        dataset=grant.dataset,
                        license_attestation_id=grant.license_attestation_id,
                        permissions_json=list(grant.permissions),
                        checksum=grant.checksum,
                        created_at=observed,
                    )
                )
                session.flush()
            elif not self._matches(existing, grant):
                raise ValueError("immutable data usage authority conflict")
            return grant

    def resolve(
        self,
        *,
        provider: str,
        dataset: str,
        purpose: DataPurpose,
        now: datetime,
    ) -> DataUsageGrant:
        observed = _aware(now, "data usage authority resolution time")
        with self.database.session_factory() as session:
            attestation = session.scalar(
                select(DataLicenseAttestationORM)
                .where(
                    DataLicenseAttestationORM.provider == provider,
                    DataLicenseAttestationORM.usage_scope == "private_research",
                    DataLicenseAttestationORM.private_research_permitted.is_(True),
                    DataLicenseAttestationORM.expires_at > observed,
                )
                .order_by(
                    DataLicenseAttestationORM.expires_at.desc(),
                    DataLicenseAttestationORM.created_at.desc(),
                    DataLicenseAttestationORM.id.desc(),
                )
                .limit(1)
            )
            if attestation is None:
                raise LookupError("active data usage authority was not found")
            authorities = tuple(
                session.scalars(
                    select(DataUsageAuthorityORM)
                    .where(
                        DataUsageAuthorityORM.provider == provider,
                        DataUsageAuthorityORM.dataset == dataset,
                        DataUsageAuthorityORM.license_attestation_id == attestation.id,
                    )
                    .order_by(
                        DataUsageAuthorityORM.created_at.desc(),
                        DataUsageAuthorityORM.id.desc(),
                    )
                )
            )
            row = next(
                (authority for authority in authorities if purpose in authority.permissions_json),
                None,
            )
            if row is None:
                raise LookupError("active data usage authority was not found")
            grant = DataUsageGrant.create(
                provider=row.provider,
                dataset=row.dataset,
                license_attestation_id=row.license_attestation_id,
                permissions=tuple(row.permissions_json),
                expires_at=_db_time(attestation.expires_at),
            )
            if not self._matches(row, grant):
                raise ValueError("immutable data usage authority conflict")
            return grant

    @staticmethod
    def _matches(row: DataUsageAuthorityORM, grant: DataUsageGrant) -> bool:
        return (
            row.id == grant.checksum
            and row.provider == grant.provider
            and row.dataset == grant.dataset
            and row.license_attestation_id == grant.license_attestation_id
            and tuple(row.permissions_json) == grant.permissions
            and row.checksum == grant.checksum
        )


__all__ = ["DataUsageAuthorityService"]
