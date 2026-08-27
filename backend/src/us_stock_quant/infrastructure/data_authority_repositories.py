from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from us_stock_quant.domain.data_authority import (
    DataAuthorityManifest,
    DataPurpose,
    DataUsageGrant,
    SourceEvidence,
)
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.infrastructure.orm import (
    DataAuthorityManifestORM,
    DataAuthoritySourceORM,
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


def _manifest_json(manifest: DataAuthorityManifest) -> dict[str, object]:
    return {
        "schema_version": manifest.schema_version,
        "purpose": manifest.purpose,
        "as_of": manifest.as_of.isoformat(),
        "universe_checksum": manifest.universe_checksum,
        "source_checksums": [source.checksum for source in manifest.sources],
        "exclusions": [list(item) for item in manifest.exclusions],
        "checksum": manifest.checksum,
    }


def _source_json(source: SourceEvidence) -> dict[str, object]:
    return {
        "grant_checksum": source.grant.checksum,
        "purpose": source.purpose,
        "evidence_ids": list(source.evidence_ids),
        "row_count": source.row_count,
        "latest_available_at": source.latest_available_at.isoformat(),
        "content_checksum": source.content_checksum,
        "checksum": source.checksum,
    }


def _source_row_id(manifest_id: str, source_checksum: str) -> str:
    return canonical_checksum({"manifest_id": manifest_id, "source_checksum": source_checksum})


class DataAuthorityRepository:
    def add(
        self,
        session: Session,
        *,
        snapshot_id: str,
        manifest: DataAuthorityManifest,
        created_at: datetime,
    ) -> None:
        created = _aware(created_at, "data authority creation time")
        by_id = session.get(DataAuthorityManifestORM, manifest.checksum)
        by_binding = session.scalar(
            select(DataAuthorityManifestORM).where(
                DataAuthorityManifestORM.snapshot_id == snapshot_id,
                DataAuthorityManifestORM.purpose == manifest.purpose,
            )
        )
        if by_id is not None or by_binding is not None:
            existing = by_id or by_binding
            if existing is None or not self._manifest_matches(
                session,
                existing,
                snapshot_id=snapshot_id,
                manifest=manifest,
            ):
                raise ValueError("immutable data authority conflict")
            return

        for source in manifest.sources:
            authority = session.get(DataUsageAuthorityORM, source.grant.checksum)
            if authority is None or not self._grant_matches(authority, source.grant):
                raise LookupError("persisted data usage authority was not found")

        session.add(
            DataAuthorityManifestORM(
                id=manifest.checksum,
                snapshot_id=snapshot_id,
                purpose=manifest.purpose,
                as_of=manifest.as_of,
                universe_checksum=manifest.universe_checksum,
                manifest_json=_manifest_json(manifest),
                checksum=manifest.checksum,
                created_at=created,
            )
        )
        session.flush()
        for source in manifest.sources:
            session.add(
                DataAuthoritySourceORM(
                    id=_source_row_id(manifest.checksum, source.checksum),
                    manifest_id=manifest.checksum,
                    usage_authority_id=source.grant.checksum,
                    provider=source.grant.provider,
                    dataset=source.grant.dataset,
                    source_json=_source_json(source),
                    checksum=source.checksum,
                )
            )
        session.flush()

    def for_snapshot(
        self,
        session: Session,
        *,
        snapshot_id: str,
        purpose: DataPurpose,
    ) -> DataAuthorityManifest | None:
        row = session.scalar(
            select(DataAuthorityManifestORM).where(
                DataAuthorityManifestORM.snapshot_id == snapshot_id,
                DataAuthorityManifestORM.purpose == purpose,
            )
        )
        if row is None:
            return None
        sources = tuple(
            self._load_source(session, source_row)
            for source_row in session.scalars(
                select(DataAuthoritySourceORM)
                .where(DataAuthoritySourceORM.manifest_id == row.id)
                .order_by(
                    DataAuthoritySourceORM.provider,
                    DataAuthoritySourceORM.dataset,
                )
            )
        )
        try:
            manifest = DataAuthorityManifest.create(
                purpose=purpose,
                as_of=_db_time(row.as_of),
                universe_checksum=row.universe_checksum,
                sources=sources,
                exclusions=tuple(
                    (str(item[0]), str(item[1])) for item in row.manifest_json["exclusions"]
                ),
            )
        except (KeyError, TypeError, ValueError, IndexError) as error:
            raise ValueError("immutable data authority conflict") from error
        if (
            row.id != manifest.checksum
            or row.checksum != manifest.checksum
            or row.purpose != manifest.purpose
            or row.snapshot_id != snapshot_id
            or row.manifest_json != _manifest_json(manifest)
        ):
            raise ValueError("immutable data authority conflict")
        return manifest

    def _load_source(
        self,
        session: Session,
        row: DataAuthoritySourceORM,
    ) -> SourceEvidence:
        authority = session.get(DataUsageAuthorityORM, row.usage_authority_id)
        if authority is None:
            raise ValueError("immutable data authority conflict")
        attestation = session.get(
            DataLicenseAttestationORM,
            authority.license_attestation_id,
        )
        if attestation is None:
            raise ValueError("immutable data authority conflict")
        grant = DataUsageGrant.create(
            provider=authority.provider,
            dataset=authority.dataset,
            license_attestation_id=authority.license_attestation_id,
            permissions=tuple(authority.permissions_json),
            expires_at=_db_time(attestation.expires_at),
        )
        if not self._grant_matches(authority, grant):
            raise ValueError("immutable data authority conflict")
        payload = row.source_json
        try:
            source = SourceEvidence.create(
                grant=grant,
                purpose=payload["purpose"],
                evidence_ids=tuple(payload["evidence_ids"]),
                row_count=payload["row_count"],
                latest_available_at=datetime.fromisoformat(str(payload["latest_available_at"])),
                content_checksum=payload["content_checksum"],
            )
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError("immutable data authority conflict") from error
        valid_row_ids = {
            source.checksum,
            _source_row_id(row.manifest_id, source.checksum),
        }
        if (
            row.id not in valid_row_ids
            or row.checksum != source.checksum
            or row.provider != grant.provider
            or row.dataset != grant.dataset
            or payload != _source_json(source)
        ):
            raise ValueError("immutable data authority conflict")
        return source

    @classmethod
    def _manifest_matches(
        cls,
        session: Session,
        row: DataAuthorityManifestORM,
        *,
        snapshot_id: str,
        manifest: DataAuthorityManifest,
    ) -> bool:
        if (
            row.id != manifest.checksum
            or row.snapshot_id != snapshot_id
            or row.purpose != manifest.purpose
            or _db_time(row.as_of) != manifest.as_of
            or row.universe_checksum != manifest.universe_checksum
            or row.manifest_json != _manifest_json(manifest)
            or row.checksum != manifest.checksum
        ):
            return False
        source_rows = tuple(
            session.scalars(
                select(DataAuthoritySourceORM)
                .where(DataAuthoritySourceORM.manifest_id == row.id)
                .order_by(
                    DataAuthoritySourceORM.provider,
                    DataAuthoritySourceORM.dataset,
                )
            )
        )
        if len(source_rows) != len(manifest.sources):
            return False
        return all(
            source_row.id
            in {
                source.checksum,
                _source_row_id(row.id, source.checksum),
            }
            and source_row.usage_authority_id == source.grant.checksum
            and source_row.provider == source.grant.provider
            and source_row.dataset == source.grant.dataset
            and source_row.source_json == _source_json(source)
            and source_row.checksum == source.checksum
            for source_row, source in zip(source_rows, manifest.sources, strict=True)
        )

    @staticmethod
    def _grant_matches(row: DataUsageAuthorityORM, grant: DataUsageGrant) -> bool:
        return (
            row.id == grant.checksum
            and row.provider == grant.provider
            and row.dataset == grant.dataset
            and row.license_attestation_id == grant.license_attestation_id
            and tuple(row.permissions_json) == grant.permissions
            and row.checksum == grant.checksum
        )


__all__ = ["DataAuthorityRepository"]
