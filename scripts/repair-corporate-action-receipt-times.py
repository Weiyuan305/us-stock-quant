#!/usr/bin/env python3
"""Append a corrected LIVE publication using the original immutable evidence."""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend" / "src"))

from sqlalchemy import select
from us_stock_quant.application.container import Container
from us_stock_quant.application.data_coordinator import (
    SnapshotCandidate,
    _frame_hash,
)
from us_stock_quant.domain.data_authority import (
    DataAuthorityManifest,
    SourceEvidence,
)
from us_stock_quant.domain.data_bootstrap import (
    BootstrapTask,
    SourceReceipt,
)
from us_stock_quant.domain.models import DataMode, DataState, SnapshotRef
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.infrastructure.data_authority_repositories import (
    DataAuthorityRepository,
)
from us_stock_quant.infrastructure.data_bootstrap_repositories import (
    DataBootstrapRepository,
)
from us_stock_quant.infrastructure.market_evidence_repositories import (
    MarketEvidenceRepository,
)
from us_stock_quant.infrastructure.market_evidence_store import (
    MarketEvidenceStore,
)
from us_stock_quant.infrastructure.orm import DataSnapshotORM


def repair(container: Container, runtime: Path, expected_snapshot_id: str) -> str:
    publication = container.live_publication
    previous_coordinator = publication.coordinator

    class ReceiptTimeCorrection:
        def stage(self, **_kwargs: object) -> SnapshotCandidate:
            database = container.database
            store = publication.store
            authority_repository = DataAuthorityRepository()
            with database.session_factory() as session:
                row = session.scalar(
                    select(DataSnapshotORM).where(
                        DataSnapshotORM.mode == DataMode.LIVE.value,
                        DataSnapshotORM.active.is_(True),
                    )
                )
                if row is None or row.id != expected_snapshot_id:
                    raise ValueError(
                        "active snapshot changed; correction was not applied"
                    )
                manifest = store.manifest_for(DataMode.LIVE, row.id)
                store.validate_manifest(
                    manifest, expected_mode=DataMode.LIVE, expected_snapshot_id=row.id
                )
                if row.manifest_json != manifest:
                    raise ValueError("snapshot database binding is invalid")
                old = tuple(
                    authority_repository.for_snapshot(
                        session, snapshot_id=row.id, purpose=purpose
                    )
                    for purpose in ("historical_backtest", "live_decision")
                )
                latest_session, state = row.latest_session, DataState(row.state)
            if any(item is None or item.schema_version != 2 for item in old):
                raise ValueError("complete v2 authority is required")

            evidence = MarketEvidenceRepository(database, MarketEvidenceStore(runtime))
            receipts_repository = DataBootstrapRepository(database)
            authorities = []
            changed = False
            for authority in old:
                assert authority is not None
                sources = []
                receipts = {(r.provider, r.dataset): r for r in authority.receipts}
                for source in authority.sources:
                    if source.grant.dataset != "us_equity_corporate_actions":
                        sources.append(source)
                        continue
                    if len(source.evidence_ids) != 1:
                        raise ValueError("one raw corporate action receipt is required")
                    identity = source.evidence_ids[0]
                    evidence.verify(identity)
                    raw, request = (
                        evidence.receipt(identity),
                        evidence.request(identity),
                    )
                    key = (source.grant.provider, source.grant.dataset)
                    aggregate = receipts[key]
                    if (
                        request.provider != source.grant.provider
                        or request.start != aggregate.coverage_start
                        or request.end != aggregate.coverage_end
                        or raw.content_checksum != source.content_checksum
                        or aggregate.normalized_sha256 != raw.content_checksum
                        or aggregate.raw_sha256
                        != canonical_checksum(list(raw.page_checksums))
                        or aggregate.parser_version != raw.parser_version
                        or raw.received_at > authority.as_of
                    ):
                        raise ValueError(
                            "correction is limited to receipt timestamp mismatches"
                        )
                    task = BootstrapTask.create(
                        provider=aggregate.provider,
                        dataset=aggregate.dataset,
                        symbol=aggregate.symbol,
                        start=aggregate.coverage_start,
                        end=aggregate.coverage_end,
                        parameters={"scope": "formal-manifest-v2"},
                        priority=0,
                        credit_cost=1,
                        created_at=raw.received_at,
                    )
                    if task.request_checksum != aggregate.request_checksum:
                        raise ValueError("source request binding is invalid")
                    corrected = SourceReceipt.create(
                        task=task,
                        received_at=raw.received_at,
                        available_at=raw.received_at,
                        raw_sha256=aggregate.raw_sha256,
                        normalized_sha256=aggregate.normalized_sha256,
                        parser_version=aggregate.parser_version,
                        license_ref=aggregate.license_ref,
                        row_count=aggregate.row_count,
                    )
                    changed |= corrected.id != aggregate.id
                    receipts_repository.complete(
                        corrected, observed_at=datetime.now(UTC)
                    )
                    receipts[key] = corrected
                    sources.append(
                        SourceEvidence.create(
                            grant=source.grant,
                            purpose=source.purpose,
                            evidence_ids=source.evidence_ids,
                            row_count=source.row_count,
                            latest_available_at=raw.received_at,
                            content_checksum=source.content_checksum,
                        )
                    )
                authorities.append(
                    DataAuthorityManifest.create_v2(
                        purpose=authority.purpose,
                        as_of=authority.as_of,
                        universe_checksum=authority.universe_checksum,
                        sources=tuple(sources),
                        exclusions=authority.exclusions,
                        receipts=tuple(receipts.values()),
                        reconciliations=authority.reconciliations,
                        universe=authority.universe,
                        readiness=authority.readiness,
                        parent_manifest_id=authority.checksum,
                    )
                )
            if not changed:
                raise ValueError(
                    "no corporate action receipt timestamp correction is needed"
                )
            frames = store.read_frames(manifest, set(manifest["files"]))
            metadata = dict(manifest["metadata"])
            metadata.pop("dataset_checksum", None)
            metadata["authority_manifest_checksums"] = {
                item.purpose: item.checksum for item in authorities
            }
            metadata["authority_correction"] = {
                "source_snapshot_id": expected_snapshot_id,
                "reason": "per_provider_corporate_action_receipt_times",
                "source_manifest_checksum": manifest["checksum"],
            }
            checksum = canonical_checksum(
                {
                    "frames": {
                        name: _frame_hash(frame) for name, frame in frames.items()
                    },
                    **metadata,
                }
            )
            metadata["dataset_checksum"] = checksum
            snapshot_id = f"live-{latest_session.isoformat()}-{checksum[:10]}"
            staged = store.stage(snapshot_id, DataMode.LIVE, frames, metadata)
            return SnapshotCandidate(
                SnapshotRef(snapshot_id, DataMode.LIVE, latest_session, state),
                staged,
                checksum,
                tuple(authorities),
            )

    publication.coordinator = ReceiptTimeCorrection()
    try:
        return publication.run().id
    finally:
        publication.coordinator = previous_coordinator


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", type=Path, required=True)
    parser.add_argument("--snapshot-id", required=True)
    args = parser.parse_args()
    container = Container.for_demo(args.runtime, project_root=ROOT, inline_runs=False)
    try:
        print(repair(container, args.runtime, args.snapshot_id))
    finally:
        container.close()


if __name__ == "__main__":
    main()
