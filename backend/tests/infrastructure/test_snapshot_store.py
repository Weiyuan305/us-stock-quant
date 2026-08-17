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
    assert manifest["files"]["bars"]["schema"] == {
        "session": "object",
        "ticker": "object",
        "adjusted_close": "float64",
    }


def test_identical_snapshot_promotion_is_idempotent_after_a_late_failure(tmp_path: Path) -> None:
    store = SnapshotStore(tmp_path)
    first = store.promote(
        store.stage("snapshot-1", DataMode.LIVE, sample_frames(), {"provider": "fixture"})
    )
    retry = store.stage("snapshot-1", DataMode.LIVE, sample_frames(), {"provider": "fixture"})

    promoted = store.promote(retry)

    assert promoted == first
    assert not retry.path.exists()
    assert store.active_manifest(DataMode.LIVE) == first


def test_conflicting_snapshot_retry_is_rejected_without_replacing_original(tmp_path: Path) -> None:
    store = SnapshotStore(tmp_path)
    original = store.promote(
        store.stage("snapshot-1", DataMode.LIVE, sample_frames(), {"provider": "fixture"})
    )
    changed = sample_frames()
    changed["bars"].loc[0, "adjusted_close"] = 101.0
    retry = store.stage("snapshot-1", DataMode.LIVE, changed, {"provider": "fixture"})

    with pytest.raises(SnapshotValidationError, match="conflicts"):
        store.promote(retry)

    assert not retry.path.exists()
    assert store.active_manifest(DataMode.LIVE) == original
    assert store.read_frame(original, "bars").iloc[0]["adjusted_close"] == 100.0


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


def test_manifest_validation_rejects_redirects_and_identity_tampering(tmp_path: Path) -> None:
    store = SnapshotStore(tmp_path)
    manifest = store.promote(
        store.stage("snapshot-1", DataMode.LIVE, sample_frames(), {"provider": "fixture"})
    )

    changed_manifests = (
        {**manifest, "unexpected": True},
        {**manifest, "snapshot_id": "snapshot-redirect"},
        {
            **manifest,
            "files": {
                **manifest["files"],
                "bars": {**manifest["files"]["bars"], "path": "../snapshot-1/bars.parquet"},
            },
        },
        {
            **manifest,
            "files": {
                **manifest["files"],
                "bars": {**manifest["files"]["bars"], "rows": 2},
            },
        },
        {
            **manifest,
            "files": {
                **manifest["files"],
                "bars": {
                    **manifest["files"]["bars"],
                    "schema": {**manifest["files"]["bars"]["schema"], "ticker": "string"},
                },
            },
        },
    )
    for changed in changed_manifests:
        with pytest.raises(SnapshotValidationError):
            store.validate_manifest(
                changed,
                expected_mode=DataMode.LIVE,
                expected_snapshot_id="snapshot-1",
            )
