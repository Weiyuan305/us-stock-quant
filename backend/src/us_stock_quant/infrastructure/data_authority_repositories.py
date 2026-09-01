from __future__ import annotations

from datetime import UTC, date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from us_stock_quant.domain.data_authority import (
    DataAuthorityManifest,
    DataPurpose,
    DataUsageGrant,
    SourceEvidence,
)
from us_stock_quant.domain.data_bootstrap import (
    AuthorityReadiness,
    ReconciliationEvidence,
    UniverseSnapshotEvidence,
)
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.infrastructure.data_bootstrap_repositories import receipt_from_row
from us_stock_quant.infrastructure.orm import (
    DataAuthorityManifestORM,
    DataAuthoritySourceORM,
    DataLicenseAttestationORM,
    DataSourceReceiptORM,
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
    base: dict[str, object] = {
        "schema_version": manifest.schema_version,
        "purpose": manifest.purpose,
        "as_of": manifest.as_of.isoformat(),
        "universe_checksum": manifest.universe_checksum,
        "source_checksums": [source.checksum for source in manifest.sources],
        "exclusions": [list(item) for item in manifest.exclusions],
        "checksum": manifest.checksum,
    }
    if manifest.schema_version == 1:
        return base
    if manifest.universe is None or manifest.readiness is None:
        raise ValueError("v2 data authority manifest is incomplete")
    base.update(
        {
            "receipt_ids": [receipt.id for receipt in manifest.receipts],
            "reconciliations": [
                {
                    "primary_receipt_id": item.primary_receipt_id,
                    "secondary_receipt_id": item.secondary_receipt_id,
                    "fields": list(item.fields),
                    "tolerance": dict(item.tolerance),
                    "maxima": dict(item.maxima),
                    "outcome": item.outcome,
                    "checksum": item.checksum,
                }
                for item in manifest.reconciliations
            ],
            "universe": {
                "as_of": manifest.universe.as_of.isoformat(),
                "source_revision": manifest.universe.source_revision,
                "revision_timestamp": manifest.universe.revision_timestamp.isoformat(),
                "members_sha256": manifest.universe.members_sha256,
                "attribution": manifest.universe.attribution,
                "license_url": manifest.universe.license_url,
                "reconstruction_version": manifest.universe.reconstruction_version,
                "checksum": manifest.universe.checksum,
            },
            "readiness": {
                "state": manifest.readiness.state,
                "eligible_symbols": list(manifest.readiness.eligible_symbols),
                "blocked_symbols": [list(item) for item in manifest.readiness.blocked_symbols],
                "completed": manifest.readiness.completed,
                "total": manifest.readiness.total,
                "next_retry_at": (
                    manifest.readiness.next_retry_at.isoformat()
                    if manifest.readiness.next_retry_at is not None
                    else None
                ),
                "checksum": manifest.readiness.checksum,
            },
            "parent_manifest_id": manifest.parent_manifest_id,
        }
    )
    return base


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
        if manifest.schema_version == 2:
            self._assert_persisted_receipts(session, manifest)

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
            schema_version = int(row.manifest_json.get("schema_version", 1))
            manifest = (
                self._load_v1(row, sources, purpose)
                if schema_version == 1
                else self._load_v2(session, row, sources, purpose)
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

    @staticmethod
    def _load_v1(
        row: DataAuthorityManifestORM,
        sources: tuple[SourceEvidence, ...],
        purpose: DataPurpose,
    ) -> DataAuthorityManifest:
        return DataAuthorityManifest.create(
            purpose=purpose,
            as_of=_db_time(row.as_of),
            universe_checksum=row.universe_checksum,
            sources=sources,
            exclusions=tuple(
                (str(item[0]), str(item[1])) for item in row.manifest_json["exclusions"]
            ),
        )

    @staticmethod
    def _load_v2(
        session: Session,
        row: DataAuthorityManifestORM,
        sources: tuple[SourceEvidence, ...],
        purpose: DataPurpose,
    ) -> DataAuthorityManifest:
        value = row.manifest_json
        receipt_rows = tuple(
            session.get(DataSourceReceiptORM, str(receipt_id))
            for receipt_id in value["receipt_ids"]
        )
        if any(item is None for item in receipt_rows):
            raise ValueError("immutable data authority conflict")
        receipts = tuple(receipt_from_row(item) for item in receipt_rows if item is not None)
        reconciliations = tuple(
            ReconciliationEvidence.create(
                primary_receipt_id=str(item["primary_receipt_id"]),
                secondary_receipt_id=str(item["secondary_receipt_id"]),
                fields=tuple(str(field) for field in item["fields"]),
                tolerance={str(key): float(number) for key, number in item["tolerance"].items()},
                maxima={str(key): float(number) for key, number in item["maxima"].items()},
                outcome=item["outcome"],
            )
            for item in value["reconciliations"]
        )
        universe_value = value["universe"]
        universe = UniverseSnapshotEvidence.create(
            as_of=date.fromisoformat(str(universe_value["as_of"])),
            source_revision=str(universe_value["source_revision"]),
            revision_timestamp=datetime.fromisoformat(str(universe_value["revision_timestamp"])),
            members_sha256=str(universe_value["members_sha256"]),
            attribution=str(universe_value["attribution"]),
            license_url=str(universe_value["license_url"]),
            reconstruction_version=str(universe_value["reconstruction_version"]),
        )
        readiness_value = value["readiness"]
        retry_value = readiness_value["next_retry_at"]
        readiness = AuthorityReadiness.create(
            state=readiness_value["state"],
            eligible_symbols=tuple(str(item) for item in readiness_value["eligible_symbols"]),
            blocked_symbols=tuple(
                (str(item[0]), str(item[1])) for item in readiness_value["blocked_symbols"]
            ),
            completed=int(readiness_value["completed"]),
            total=int(readiness_value["total"]),
            next_retry_at=(
                datetime.fromisoformat(str(retry_value)) if retry_value is not None else None
            ),
        )
        return DataAuthorityManifest.create_v2(
            purpose=purpose,
            as_of=_db_time(row.as_of),
            universe_checksum=row.universe_checksum,
            sources=sources,
            exclusions=tuple((str(item[0]), str(item[1])) for item in value["exclusions"]),
            receipts=receipts,
            reconciliations=reconciliations,
            universe=universe,
            readiness=readiness,
            parent_manifest_id=(
                str(value["parent_manifest_id"])
                if value["parent_manifest_id"] is not None
                else None
            ),
        )

    @staticmethod
    def _assert_persisted_receipts(session: Session, manifest: DataAuthorityManifest) -> None:
        for receipt in manifest.receipts:
            row = session.get(DataSourceReceiptORM, receipt.id)
            if row is None:
                raise LookupError("persisted data source receipt was not found")
            if receipt_from_row(row) != receipt:
                raise ValueError("immutable data source receipt conflict")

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
