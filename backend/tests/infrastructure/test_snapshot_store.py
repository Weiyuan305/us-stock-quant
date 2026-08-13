from pathlib import Path

import pandas as pd
import pytest

from us_stock_quant.domain.models import DataMode
from us_stock_quant.infrastructure.snapshot_store import SnapshotStore, SnapshotValidationError


def sample_frames() -> dict[str, pd.DataFrame]:
    return {
        "bars": pd.DataFrame(
            [{"session": "2026-08-05", "ticker": "AAPL", "adjusted_close": 100.0}]
        ),
        "fundamentals": pd.DataFrame([{"ticker": "AAPL", "roe": 0.3}]),
    }


def test_snapshot_is_invisible_until_atomic_promotion(tmp_path: Path) -> None:
    store = SnapshotStore(tmp_path)
    staged = store.stage("snapshot-1", DataMode.DEMO, sample_frames(), {"provider": "demo"})

    assert store.active_manifest(DataMode.DEMO) is None
    assert staged.path.name.startswith(".staging-")
    assert set(staged.manifest["files"]) == {"bars", "fundamentals"}

    manifest = store.promote(staged)

    assert store.active_manifest(DataMode.DEMO) == manifest
    assert store.read_frame(manifest, "bars").iloc[0]["ticker"] == "AAPL"


def test_failed_validation_preserves_previous_active_snapshot(tmp_path: Path) -> None:
    store = SnapshotStore(tmp_path)
    first = store.stage("snapshot-1", DataMode.LIVE, sample_frames(), {"provider": "fixture"})
    active = store.promote(first)

    with pytest.raises(SnapshotValidationError):
        store.stage("snapshot-2", DataMode.LIVE, {"bars": pd.DataFrame()}, {"provider": "fixture"})

    assert store.active_manifest(DataMode.LIVE) == active


def test_active_pointer_is_a_rebuildable_cache(tmp_path: Path) -> None:
    store = SnapshotStore(tmp_path)
    manifest = store.promote(
        store.stage("snapshot-1", DataMode.LIVE, sample_frames(), {"provider": "fixture"})
    )

    store.activate(None, mode=DataMode.LIVE)
    assert store.active_manifest(DataMode.LIVE) is None
    assert store.manifest_for(DataMode.LIVE, "snapshot-1") == manifest

    store.activate(manifest)
    assert store.active_manifest(DataMode.LIVE) == manifest
