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


def test_materialized_snapshot_does_not_create_an_active_file_pointer(tmp_path: Path) -> None:
    store = SnapshotStore(tmp_path)
    staged = store.stage("snapshot-1", DataMode.DEMO, sample_frames(), {"provider": "demo"})

    assert store.active_manifest(DataMode.DEMO) is None
    assert staged.path.name.startswith(".staging-")
    assert set(staged.manifest["files"]) == {"bars", "fundamentals"}

    manifest = store.materialize(staged)

    assert store.active_manifest(DataMode.DEMO) is None
    assert store.read_frame(manifest, "bars").iloc[0]["ticker"] == "AAPL"
    assert manifest["files"]["bars"]["schema"] == {
        "session": "object",
        "ticker": "object",
        "adjusted_close": "float64",
    }


def test_identical_snapshot_materialization_is_idempotent_after_a_late_failure(
    tmp_path: Path,
) -> None:
    store = SnapshotStore(tmp_path)
    first = store.materialize(
        store.stage("snapshot-1", DataMode.LIVE, sample_frames(), {"provider": "fixture"})
    )
    retry = store.stage("snapshot-1", DataMode.LIVE, sample_frames(), {"provider": "fixture"})

    promoted = store.materialize(retry)

    assert promoted == first
    assert not retry.path.exists()
    assert store.active_manifest(DataMode.LIVE) is None


def test_conflicting_snapshot_retry_is_rejected_without_replacing_original(tmp_path: Path) -> None:
    store = SnapshotStore(tmp_path)
    original = store.materialize(
        store.stage("snapshot-1", DataMode.LIVE, sample_frames(), {"provider": "fixture"})
    )
    changed = sample_frames()
    changed["bars"].loc[0, "adjusted_close"] = 101.0
    retry = store.stage("snapshot-1", DataMode.LIVE, changed, {"provider": "fixture"})

    with pytest.raises(SnapshotValidationError, match="conflicts"):
        store.materialize(retry)

    assert not retry.path.exists()
    assert store.active_manifest(DataMode.LIVE) is None
    assert store.read_frame(original, "bars").iloc[0]["adjusted_close"] == 100.0


def test_failed_validation_preserves_previous_materialized_snapshot(tmp_path: Path) -> None:
    store = SnapshotStore(tmp_path)
    first = store.stage("snapshot-1", DataMode.LIVE, sample_frames(), {"provider": "fixture"})
    active = store.materialize(first)

    with pytest.raises(SnapshotValidationError):
        store.stage("snapshot-2", DataMode.LIVE, {"bars": pd.DataFrame()}, {"provider": "fixture"})

    assert store.manifest_for(DataMode.LIVE, "snapshot-1") == active
    assert store.active_manifest(DataMode.LIVE) is None


def test_legacy_active_pointer_is_non_authoritative(tmp_path: Path) -> None:
    store = SnapshotStore(tmp_path)
    manifest = store.materialize(
        store.stage("snapshot-1", DataMode.LIVE, sample_frames(), {"provider": "fixture"})
    )
    pointer = tmp_path / "live" / "active.json"
    pointer.write_text("{not-json", encoding="utf-8")

    assert store.manifest_for(DataMode.LIVE, "snapshot-1") == manifest


def test_manifest_validation_rejects_redirects_and_identity_tampering(tmp_path: Path) -> None:
    store = SnapshotStore(tmp_path)
    manifest = store.materialize(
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


@pytest.mark.parametrize(
    "snapshot_id",
    ("", "..", ".hidden", "../escape", "nested/path", "space id", " trailing"),
)
def test_snapshot_id_rejects_path_and_hidden_member_injection(
    tmp_path: Path,
    snapshot_id: str,
) -> None:
    store = SnapshotStore(tmp_path / "snapshots")

    with pytest.raises(SnapshotValidationError, match="snapshot id"):
        store.stage(snapshot_id, DataMode.LIVE, sample_frames(), {"provider": "fixture"})
    with pytest.raises(SnapshotValidationError, match="snapshot id"):
        store.manifest_for(DataMode.LIVE, snapshot_id)


def test_materialization_rejects_a_preexisting_final_symlink(tmp_path: Path) -> None:
    store = SnapshotStore(tmp_path / "snapshots")
    staged = store.stage("snapshot-1", DataMode.LIVE, sample_frames(), {"provider": "fixture"})
    outside = tmp_path / "outside"
    outside.mkdir()
    (store.root / "live" / "snapshot-1").symlink_to(outside, target_is_directory=True)

    with pytest.raises(SnapshotValidationError, match="materialized snapshot path"):
        store.materialize(staged)

    assert staged.path.exists()
    assert list(outside.iterdir()) == []


def test_snapshot_store_rejects_a_symbolic_link_root(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.mkdir()
    link = tmp_path / "snapshots"
    link.symlink_to(target, target_is_directory=True)

    with pytest.raises(SnapshotValidationError, match="root"):
        SnapshotStore(link)
