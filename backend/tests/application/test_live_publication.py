from __future__ import annotations

import os
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pandas as pd

from us_stock_quant.domain.models import DataMode
from us_stock_quant.infrastructure.snapshot_store import SnapshotStore


def _frames(value: float = 1.0) -> dict[str, pd.DataFrame]:
    return {
        "bars": pd.DataFrame([{"session": date(2026, 8, 18), "ticker": "AAPL", "value": value}])
    }


def test_materialized_snapshot_does_not_create_an_authoritative_file_pointer(
    tmp_path: Path,
) -> None:
    store = SnapshotStore(tmp_path / "snapshots")
    staged = store.stage("live-a", DataMode.LIVE, _frames(), {"latest_session": "2026-08-18"})

    manifest = store.materialize(staged)

    assert manifest["snapshot_id"] == "live-a"
    assert store.active_manifest(DataMode.LIVE) is None
    assert store.manifest_for(DataMode.LIVE, "live-a") == manifest


def test_orphan_cleanup_is_bounded_old_only_and_preserves_database_references(
    tmp_path: Path,
) -> None:
    store = SnapshotStore(tmp_path / "snapshots")
    referenced = store.materialize(
        store.stage("live-referenced", DataMode.LIVE, _frames(), {"kind": "referenced"})
    )
    store.materialize(store.stage("live-orphan", DataMode.LIVE, _frames(2.0), {"kind": "orphan"}))
    recent = store.materialize(
        store.stage("live-recent", DataMode.LIVE, _frames(3.0), {"kind": "recent"})
    )
    old_staging = store.stage("live-staging", DataMode.LIVE, _frames(4.0), {"kind": "staging"})
    now = datetime(2026, 8, 19, 12, tzinfo=UTC)
    old_timestamp = (now - timedelta(hours=25)).timestamp()
    for name in ("live-referenced", "live-orphan"):
        os.utime(store.root / "live" / name, (old_timestamp, old_timestamp))
    os.utime(old_staging.path, (old_timestamp, old_timestamp))

    removed = store.cleanup_orphans(
        DataMode.LIVE,
        {referenced["snapshot_id"]},
        now=now,
    )

    assert removed == (old_staging.path.name, "live-orphan")
    assert store.manifest_for(DataMode.LIVE, "live-referenced") == referenced
    assert store.manifest_for(DataMode.LIVE, "live-recent") == recent
