from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from urllib.parse import urlsplit

from sqlalchemy import select

from us_stock_quant.domain.data_authority import (
    DataPermission,
    DataUsageGrant,
)
from us_stock_quant.domain.signals import canonical_checksum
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
            self._add_grant(session, grant, observed)
            return grant

    def attest_and_register(
        self,
        *,
        provider: str,
        dataset: str,
        terms_url: str,
        document_checksum: str,
        expires_at: datetime,
        permissions: tuple[DataPermission, ...],
        confirmed: bool,
    ) -> DataUsageGrant:
        if confirmed is not True:
            raise ValueError("license attestation requires explicit confirmation")
        if type(provider) is not str or not provider or provider.strip() != provider:
            raise ValueError("license provider is invalid")
        parsed = urlsplit(terms_url)
        if (
            type(terms_url) is not str
            or parsed.scheme != "https"
            or not parsed.netloc
            or parsed.fragment
            or parsed.username is not None
            or parsed.password is not None
        ):
            raise ValueError("license terms URL is invalid")
        if (
            type(document_checksum) is not str
            or len(document_checksum) != 64
            or any(character not in "0123456789abcdef" for character in document_checksum)
        ):
            raise ValueError("license document checksum is invalid")
        created_at = _aware(self.clock(), "license attestation clock")
        expiry = _aware(expires_at, "license expiry")
        if expiry <= created_at:
            raise ValueError("license attestation is expired")
        payload = {
            "authority": "user-attested-data-license-v1",
            "provider": provider,
            "usage_scope": "private_research",
            "terms_url": terms_url,
            "document_checksum": document_checksum,
            "private_research_permitted": True,
            "source": "user_attested",
            "expires_at": expiry,
        }
        attestation_id = canonical_checksum(payload)
        grant = DataUsageGrant.create(
            provider=provider,
            dataset=dataset,
            license_attestation_id=attestation_id,
            permissions=permissions,
            expires_at=expiry,
        )
        with self.database.session_factory.begin() as session:
            attestation = session.get(DataLicenseAttestationORM, attestation_id)
            if attestation is None:
                session.add(
                    DataLicenseAttestationORM(
                        id=attestation_id,
                        provider=provider,
                        usage_scope="private_research",
                        terms_url=terms_url,
                        document_checksum=document_checksum,
                        private_research_permitted=True,
                        source="user_attested",
                        checksum=attestation_id,
                        expires_at=expiry,
                        created_at=created_at,
                    )
                )
                session.flush()
            elif not self._attestation_matches(
                attestation,
                provider=provider,
                terms_url=terms_url,
                document_checksum=document_checksum,
                expires_at=expiry,
            ):
                raise ValueError("immutable license attestation conflict")
            self._add_grant(session, grant, created_at)
        return grant

    def resolve(
        self,
        *,
        provider: str,
        dataset: str,
        purpose: DataPermission,
        now: datetime,
    ) -> DataUsageGrant:
        observed = _aware(now, "data usage authority resolution time")
        with self.database.session_factory() as session:
            authorities = session.execute(
                select(DataUsageAuthorityORM, DataLicenseAttestationORM)
                .join(
                    DataLicenseAttestationORM,
                    DataUsageAuthorityORM.license_attestation_id == DataLicenseAttestationORM.id,
                )
                .where(
                    DataUsageAuthorityORM.provider == provider,
                    DataUsageAuthorityORM.dataset == dataset,
                    DataLicenseAttestationORM.provider == provider,
                    DataLicenseAttestationORM.usage_scope == "private_research",
                    DataLicenseAttestationORM.private_research_permitted.is_(True),
                    DataLicenseAttestationORM.expires_at > observed,
                )
                .order_by(
                    DataLicenseAttestationORM.expires_at.desc(),
                    DataLicenseAttestationORM.created_at.desc(),
                    DataLicenseAttestationORM.id.desc(),
                    DataUsageAuthorityORM.created_at.desc(),
                    DataUsageAuthorityORM.id.desc(),
                )
            )
            for row, attestation in authorities:
                if purpose not in row.permissions_json:
                    continue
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
            raise LookupError("active data usage authority was not found")

    def confirmed_until(
        self,
        *,
        provider: str,
        dataset: str,
        terms_url: str,
        document_checksum: str,
        permissions: tuple[DataPermission, ...],
    ) -> datetime | None:
        observed = _aware(self.clock(), "data usage authority clock")
        with self.database.session_factory() as session:
            rows = session.execute(
                select(DataUsageAuthorityORM, DataLicenseAttestationORM)
                .join(
                    DataLicenseAttestationORM,
                    DataUsageAuthorityORM.license_attestation_id == DataLicenseAttestationORM.id,
                )
                .where(
                    DataUsageAuthorityORM.provider == provider,
                    DataUsageAuthorityORM.dataset == dataset,
                    DataLicenseAttestationORM.provider == provider,
                    DataLicenseAttestationORM.terms_url == terms_url,
                    DataLicenseAttestationORM.document_checksum == document_checksum,
                    DataLicenseAttestationORM.expires_at > observed,
                )
                .order_by(DataLicenseAttestationORM.expires_at.desc())
            )
            for row, attestation in rows:
                expiry = _db_time(attestation.expires_at)
                if not set(permissions) <= set(
                    row.permissions_json
                ) or not self._attestation_matches(
                    attestation,
                    provider=provider,
                    terms_url=terms_url,
                    document_checksum=document_checksum,
                    expires_at=expiry,
                ):
                    continue
                grant = DataUsageGrant.create(
                    provider=provider,
                    dataset=dataset,
                    license_attestation_id=attestation.id,
                    permissions=tuple(row.permissions_json),
                    expires_at=expiry,
                )
                if self._matches(row, grant):
                    return expiry
        return None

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

    @classmethod
    def _add_grant(
        cls,
        session,  # type: ignore[no-untyped-def]
        grant: DataUsageGrant,
        created_at: datetime,
    ) -> None:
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
                    created_at=created_at,
                )
            )
            session.flush()
        elif not cls._matches(existing, grant):
            raise ValueError("immutable data usage authority conflict")

    @staticmethod
    def _attestation_matches(
        row: DataLicenseAttestationORM,
        *,
        provider: str,
        terms_url: str,
        document_checksum: str,
        expires_at: datetime,
    ) -> bool:
        return (
            row.provider == provider
            and row.usage_scope == "private_research"
            and row.terms_url == terms_url
            and row.document_checksum == document_checksum
            and row.private_research_permitted is True
            and row.source == "user_attested"
            and row.checksum == row.id
            and _db_time(row.expires_at) == expires_at
        )


__all__ = ["DataUsageAuthorityService"]
