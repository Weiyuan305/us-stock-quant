#!/usr/bin/env python3
"""Append a LIVE snapshot with archived Massive gaps filled; preserve all originals.

Uses the existing atomic publication service, just like the receipt-time repair.
There are no provider/model requests and no edits to old prices or receipts.
"""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend" / "src"))

from sqlalchemy import select
from us_stock_quant.application.authoritative_market_data import (
    AuthoritativeMarketDataService,
)
from us_stock_quant.application.container import Container
from us_stock_quant.application.data_coordinator import SnapshotCandidate, _frame_hash
from us_stock_quant.application.market_reconciliation import MarketEvidenceReconciler
from us_stock_quant.domain.data_authority import DataAuthorityManifest, SourceEvidence
from us_stock_quant.domain.data_bootstrap import (
    BootstrapTask,
    ReconciliationEvidence,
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
from us_stock_quant.infrastructure.market_evidence_store import MarketEvidenceStore
from us_stock_quant.infrastructure.massive_evidence_window import (
    MassiveEvidencePart,
    restore_massive_evidence,
)
from us_stock_quant.infrastructure.orm import DataSnapshotORM


def repair(container: Container, runtime: Path, expected_snapshot_id: str) -> str:
    publication = container.live_publication
    previous_coordinator = publication.coordinator

    class ArchiveWindowCorrection:
        def stage(self, **_kwargs: object) -> SnapshotCandidate:
            database, store = container.database, publication.store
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
            original = old[0]
            assert original is not None
            evidence = MarketEvidenceRepository(database, MarketEvidenceStore(runtime))
            secondary = next(
                source
                for source in original.sources
                if source.grant.provider == "massive_bars"
            )
            primary = next(
                source
                for source in original.sources
                if source.grant.provider == "alpaca_sip"
            )
            base_id = secondary.evidence_ids[0]
            if len(secondary.evidence_ids) > 1:
                frozen = restore_massive_evidence(
                    tuple(
                        MassiveEvidencePart(
                            evidence.receipt(identity),
                            evidence.request(identity),
                            evidence.daily_bars(identity),
                            evidence.raw_pages(identity),
                        )
                        for identity in secondary.evidence_ids
                    ),
                    content_checksum=secondary.content_checksum,
                    as_of=original.as_of,
                )
                base_id = frozen.receipt_ids[0]
            window = evidence.massive_window(base_id, as_of=original.as_of)
            if (
                set(window.receipt_ids) == set(secondary.evidence_ids)
                and window.content_checksum == secondary.content_checksum
            ):
                raise ValueError("no archived Massive coverage correction is needed")
            primary_ids = tuple(
                identity
                for identity in primary.evidence_ids
                if evidence.request(identity).adjustment == "raw"
            )
            if len(primary_ids) != 1:
                raise ValueError("one raw primary receipt is required")
            primary_id = primary_ids[0]
            evidence.verify(primary_id)
            primary_rows = tuple(
                row
                for row in evidence.daily_bars(primary_id)
                if row.ticker in window.request.symbols
                and window.request.start <= row.session <= window.request.end
            )
            frame = AuthoritativeMarketDataService._reconciliation_frame
            reconciliation = MarketEvidenceReconciler().reconcile(
                frame(primary_rows, primary_id),
                frame(window.rows, window.reconciliation_receipt_id),
            )
            if reconciliation.coverage_ratio != 1.0:
                raise ValueError(
                    "archived evidence does not complete the verification window"
                )
            receipt_repository = DataBootstrapRepository(database)
            authorities = []
            for authority in old:
                assert authority is not None and authority.readiness is not None
                sources = []
                receipts = {
                    (receipt.provider, receipt.dataset): receipt
                    for receipt in authority.receipts
                }
                for source in authority.sources:
                    if source.grant.provider != "massive_bars":
                        sources.append(source)
                        continue
                    if (
                        source.evidence_ids != secondary.evidence_ids
                        or source.content_checksum != secondary.content_checksum
                    ):
                        raise ValueError(
                            "source purposes disagree on original Massive lineage"
                        )
                    key = (source.grant.provider, source.grant.dataset)
                    aggregate = receipts[key]
                    if (
                        aggregate.coverage_start != window.request.start
                        or aggregate.coverage_end != window.request.end
                    ):
                        raise ValueError(
                            "archive correction cannot change the verification scope"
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
                        created_at=window.received_at,
                    )
                    if task.request_checksum != aggregate.request_checksum:
                        raise ValueError("source request binding is invalid")
                    latest_available = max(row.available_at for row in window.rows)
                    corrected = SourceReceipt.create(
                        task=task,
                        received_at=window.received_at,
                        available_at=latest_available,
                        raw_sha256=window.raw_checksum,
                        normalized_sha256=window.content_checksum,
                        parser_version=window.parser_version,
                        license_ref=aggregate.license_ref,
                        row_count=window.source_row_count,
                    )
                    receipt_repository.complete(
                        corrected, observed_at=datetime.now(UTC)
                    )
                    receipts[key] = corrected
                    sources.append(
                        SourceEvidence.create(
                            grant=source.grant,
                            purpose=source.purpose,
                            evidence_ids=window.receipt_ids,
                            row_count=window.source_row_count,
                            latest_available_at=latest_available,
                            content_checksum=window.content_checksum,
                        )
                    )
                eligible = authority.readiness.eligible_symbols
                if any(
                    reconciliation.status_by_symbol.get(ticker) != "passed"
                    for ticker in eligible
                ):
                    raise ValueError(
                        "archived reconciliation did not pass for every eligible symbol"
                    )
                maximum = max(
                    (
                        reconciliation.price_mismatch_ratio_by_symbol[ticker] or 0.0
                        for ticker in eligible
                    ),
                    default=0.0,
                )
                updated_reconciliations = []
                old_secondary = next(
                    receipt
                    for receipt in authority.receipts
                    if receipt.provider == "massive_bars"
                )
                for item in authority.reconciliations:
                    if item.secondary_receipt_id != old_secondary.id or item.fields != (
                        "price_mismatch_ratio",
                    ):
                        raise ValueError(
                            "reconciliation correction scope is unsupported"
                        )
                    if maximum > item.tolerance["price_mismatch_ratio"]:
                        raise ValueError(
                            "archived evidence exceeds the unchanged price tolerance"
                        )
                    updated_reconciliations.append(
                        ReconciliationEvidence.create(
                            primary_receipt_id=item.primary_receipt_id,
                            secondary_receipt_id=receipts[
                                ("massive_bars", "us_equity_daily_bars")
                            ].id,
                            fields=item.fields,
                            tolerance=dict(item.tolerance),
                            maxima={"price_mismatch_ratio": maximum},
                            outcome="passed",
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
                        reconciliations=tuple(updated_reconciliations),
                        universe=authority.universe,
                        readiness=authority.readiness,
                        parent_manifest_id=authority.checksum,
                    )
                )
            frames = store.read_frames(manifest, set(manifest["files"]))
            metadata = dict(manifest["metadata"])
            metadata.pop("dataset_checksum", None)
            metadata["authority_manifest_checksums"] = {
                item.purpose: item.checksum for item in authorities
            }
            metadata["authority_correction"] = {
                "source_snapshot_id": expected_snapshot_id,
                "reason": "massive_archived_window",
                "source_manifest_checksum": manifest["checksum"],
                "receipt_ids": list(window.receipt_ids),
            }
            metadata["reconciliation"] = {
                "coverage_ratio": reconciliation.coverage_ratio,
                "maximum_price_mismatch_ratio": max(
                    (
                        value or 0.0
                        for value in reconciliation.price_mismatch_ratio_by_symbol.values()
                    ),
                    default=0.0,
                ),
                "maximum_volume_mismatch_ratio": max(
                    (
                        value or 0.0
                        for value in reconciliation.volume_mismatch_ratio_by_symbol.values()
                    ),
                    default=0.0,
                ),
                "maximum_difference": max(
                    (
                        value or 0.0
                        for value in reconciliation.maximum_difference_by_symbol.values()
                    ),
                    default=0.0,
                ),
                "checksum": reconciliation.checksum,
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

    publication.coordinator = ArchiveWindowCorrection()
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
