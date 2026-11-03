from __future__ import annotations

import os
from pathlib import Path

import pandas as pd
import pytest

from us_stock_quant.infrastructure import research_artifacts as artifact_module
from us_stock_quant.infrastructure.research_artifacts import ResearchArtifactStore

EVALUATION_ID = "a" * 64


def frames(seed: float = 1.0, *, evaluation_id: str = EVALUATION_ID) -> dict[str, object]:
    return {
        "rolling_metrics": pd.DataFrame(
            [
                {
                    "horizon": 20,
                    "pearson_ic": seed,
                    "rank_ic": seed,
                    "icir": seed,
                    "direction_hit_rate": 0.75,
                }
            ]
        ),
        "quintile_returns": pd.DataFrame([{"horizon": 20, "quintile_spread": seed}]),
        "neutralization_residuals": pd.DataFrame([{"neutralized_rank_ic": seed, "turnover": 0.2}]),
        "gate_evidence": {
            "gates": [
                {
                    "code": "minimum_rank_ic_20d",
                    "state": "passed",
                    "actual": seed,
                    "threshold": 0.02,
                    "hard": True,
                    "reason": "The fixed gate passed.",
                }
            ],
            "ablation": {
                "baseline_gross_sharpe": 0.2,
                "baseline_net_sharpe": 0.1,
                "baseline_turnover": 0.3,
                "baseline_cost": 0.001,
                "combined_gross_sharpe": 0.4,
                "combined_net_sharpe": 0.3,
                "combined_turnover": 0.4,
                "combined_cost": 0.002,
            },
        },
        "evaluation_metadata": {
            "schema_version": 1,
            "mode": "live",
            "evaluation_id": evaluation_id,
            "factor_version_id": "b" * 64,
            "context_snapshot_id": "context-1",
            "data_manifest_checksum": "c" * 64,
            "judge_policy_version": "factor-promotion-v1",
            "verdict": "qualified",
            "created_at": "2026-08-18T00:00:00+00:00",
        },
    }


def test_artifacts_publish_atomically_and_read_verifies_exact_members(tmp_path: Path) -> None:
    store = ResearchArtifactStore(tmp_path)
    manifest = store.write_evaluation(EVALUATION_ID, frames())

    root = tmp_path / "research" / "factor-evaluations" / EVALUATION_ID
    assert set(manifest) == set(frames())
    assert set(path.name for path in root.iterdir()) == {
        "rolling-metrics.parquet",
        "quintile-returns.parquet",
        "neutralization-residuals.parquet",
        "gate-evidence.json",
        "evaluation-metadata.json",
        "manifest.json",
    }
    restored = store.read_evaluation(EVALUATION_ID)
    assert restored["gate_evidence"] == frames()["gate_evidence"]
    assert len(restored["rolling_metrics"]) == 1
    assert not list((tmp_path / "research" / "factor-evaluations").glob("*.staging-*"))


def test_verified_artifact_read_returns_only_json_safe_allowlisted_evidence(tmp_path: Path) -> None:
    store = ResearchArtifactStore(tmp_path)
    manifest = store.write_evaluation(EVALUATION_ID, frames())

    restored = store.read_verified(EVALUATION_ID, expected_manifest=manifest)

    assert restored["rolling_metrics"] == [
        {
            "horizon": 20,
            "pearson_ic": 1.0,
            "rank_ic": 1.0,
            "icir": 1.0,
            "direction_hit_rate": 0.75,
        }
    ]
    assert restored["gate_evidence"] == frames()["gate_evidence"]
    assert set(restored) == set(frames())


def test_verified_artifact_read_maps_allowed_missing_metrics_to_json_null(tmp_path: Path) -> None:
    store = ResearchArtifactStore(tmp_path)
    payload = frames()
    payload["neutralization_residuals"] = pd.DataFrame(
        [{"neutralized_rank_ic": float("nan"), "turnover": 0.2}]
    )
    manifest = store.write_evaluation(EVALUATION_ID, payload)

    restored = store.read_verified(EVALUATION_ID, expected_manifest=manifest)

    assert restored["neutralization_residuals"] == [{"neutralized_rank_ic": None, "turnover": 0.2}]


def test_artifacts_are_content_addressed_idempotent_and_conflict_on_changed_content(
    tmp_path: Path,
) -> None:
    store = ResearchArtifactStore(tmp_path)
    first = store.write_evaluation(EVALUATION_ID, frames())
    assert store.write_evaluation(EVALUATION_ID, frames()) == first

    with pytest.raises(ValueError, match="immutable artifact conflict"):
        store.write_evaluation(EVALUATION_ID, frames(seed=2.0))


def test_artifact_read_detects_checksum_extra_member_and_symlink(tmp_path: Path) -> None:
    store = ResearchArtifactStore(tmp_path)
    store.write_evaluation(EVALUATION_ID, frames())
    root = tmp_path / "research" / "factor-evaluations" / EVALUATION_ID

    (root / "gate-evidence.json").write_text("{}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="artifact integrity"):
        store.read_evaluation(EVALUATION_ID)

    other = "b" * 64
    store.write_evaluation(other, frames(evaluation_id=other))
    other_root = tmp_path / "research" / "factor-evaluations" / other
    (other_root / "extra.txt").write_text("not allowed", encoding="utf-8")
    with pytest.raises(ValueError, match="artifact members"):
        store.read_evaluation(other)

    third = "c" * 64
    store.write_evaluation(third, frames(evaluation_id=third))
    third_root = tmp_path / "research" / "factor-evaluations" / third
    target = third_root / "gate-evidence.json"
    content = target.read_text(encoding="utf-8")
    target.unlink()
    outside = tmp_path / "outside.json"
    outside.write_text(content, encoding="utf-8")
    target.symlink_to(outside)
    with pytest.raises(ValueError, match="symlink"):
        store.read_evaluation(third)


@pytest.mark.parametrize("evaluation_id", ["../escape", "/tmp/escape", "A" * 64, "short"])
def test_artifact_store_rejects_unsafe_evaluation_identity(
    tmp_path: Path, evaluation_id: str
) -> None:
    with pytest.raises(ValueError, match="evaluation id"):
        ResearchArtifactStore(tmp_path).write_evaluation(evaluation_id, frames())


def test_artifact_store_rejects_raw_provider_model_and_secret_payload(tmp_path: Path) -> None:
    store = ResearchArtifactStore(tmp_path)
    for forbidden in ("raw_provider_payload", "model_response", "secret", "api_token"):
        payload = frames()
        payload["evaluation_metadata"] = {
            "schema_version": 1,
            "mode": "live",
            "evaluation_id": EVALUATION_ID,
            forbidden: "private",
        }
        with pytest.raises(ValueError, match="forbidden artifact content"):
            store.write_evaluation(EVALUATION_ID, payload)


def test_artifact_write_failure_cleans_staging_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = ResearchArtifactStore(tmp_path)

    def fail(*args, **kwargs):  # type: ignore[no-untyped-def]
        raise OSError("disk failure")

    monkeypatch.setattr(pd.DataFrame, "to_parquet", fail)
    with pytest.raises(OSError, match="disk failure"):
        store.write_evaluation(EVALUATION_ID, frames())

    root = tmp_path / "research" / "factor-evaluations"
    assert not (root / EVALUATION_ID).exists()
    assert not list(root.glob("*.staging-*"))


def test_artifact_store_rejects_symlinked_ancestor_root_before_resolve(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    linked = tmp_path / "linked"
    linked.symlink_to(real, target_is_directory=True)

    with pytest.raises(ValueError, match="symlink"):
        ResearchArtifactStore(linked / "runtime")


def test_artifact_read_rejects_hardlinks_and_nonregular_members(tmp_path: Path) -> None:
    store = ResearchArtifactStore(tmp_path)
    store.write_evaluation(EVALUATION_ID, frames())
    root = tmp_path / "research" / "factor-evaluations" / EVALUATION_ID
    member = root / "gate-evidence.json"
    hardlink = tmp_path / "hardlink.json"
    os.link(member, hardlink)

    with pytest.raises(ValueError, match="regular single-link"):
        store.read_evaluation(EVALUATION_ID)


@pytest.mark.parametrize(
    ("member", "replacement"),
    [
        (
            "rolling_metrics",
            pd.DataFrame([{"horizon": 20, "rank_ic": 0.1}]),
        ),
        (
            "quintile_returns",
            pd.DataFrame([{"horizon": "20", "quintile_spread": 0.1}]),
        ),
        (
            "neutralization_residuals",
            pd.DataFrame([{"neutralized_rank_ic": 0.1, "turnover": "small"}]),
        ),
        (
            "rolling_metrics",
            pd.DataFrame(
                [
                    {
                        "horizon": 20,
                        "pearson_ic": 0.1,
                        "rank_ic": 0.1,
                        "icir": 0.2,
                        "direction_hit_rate": 0.6,
                    }
                ],
                dtype="float32",
            ).assign(horizon=lambda value: value["horizon"].astype("int64")),
        ),
        (
            "quintile_returns",
            pd.DataFrame({"horizon": pd.Series([20], dtype="int32"), "quintile_spread": [0.1]}),
        ),
    ],
)
def test_artifact_store_enforces_exact_parquet_schema_and_dtypes(
    tmp_path: Path, member: str, replacement: pd.DataFrame
) -> None:
    payload = frames()
    payload[member] = replacement

    with pytest.raises(ValueError, match="artifact schema"):
        ResearchArtifactStore(tmp_path).write_evaluation(EVALUATION_ID, payload)


def test_artifact_store_enforces_json_schema_depth_strings_and_disguised_values(
    tmp_path: Path,
) -> None:
    store = ResearchArtifactStore(tmp_path)
    wrong = frames()
    wrong["evaluation_metadata"] = {
        **wrong["evaluation_metadata"],  # type: ignore[dict-item]
        "extra": "not allowed",
    }
    with pytest.raises(ValueError, match="artifact schema"):
        store.write_evaluation(EVALUATION_ID, wrong)

    disguised = frames()
    disguised["gate_evidence"] = {
        **disguised["gate_evidence"],  # type: ignore[dict-item]
        "ablation": {
            **disguised["gate_evidence"]["ablation"],  # type: ignore[index]
            "baseline_net_sharpe": "credential payload",
        },
    }
    with pytest.raises(ValueError, match="forbidden artifact content"):
        store.write_evaluation(EVALUATION_ID, disguised)

    deep = frames()
    deep["gate_evidence"] = {"gates": [], "ablation": {"nested": [[[[[[1]]]]]]}}
    with pytest.raises(ValueError, match="artifact schema"):
        store.write_evaluation(EVALUATION_ID, deep)


def test_artifact_metadata_binds_storage_identity_and_expected_evaluation_authority(
    tmp_path: Path,
) -> None:
    store = ResearchArtifactStore(tmp_path)
    wrong_identity = frames()
    wrong_identity["evaluation_metadata"] = {
        **wrong_identity["evaluation_metadata"],  # type: ignore[dict-item]
        "evaluation_id": "d" * 64,
    }
    with pytest.raises(ValueError, match="artifact metadata identity"):
        store.write_evaluation(EVALUATION_ID, wrong_identity)

    payload = frames()
    store.write_evaluation(EVALUATION_ID, payload)
    wrong_authority = {
        **payload["evaluation_metadata"],  # type: ignore[dict-item]
        "context_snapshot_id": "other-context",
    }
    with pytest.raises(ValueError, match="artifact metadata authority"):
        store.read_evaluation(EVALUATION_ID, expected_metadata=wrong_authority)


def test_artifact_store_enforces_member_row_and_byte_bounds(tmp_path: Path) -> None:
    too_many = frames()
    too_many["rolling_metrics"] = pd.concat(
        [too_many["rolling_metrics"]] * 10_001, ignore_index=True
    )
    with pytest.raises(ValueError, match="artifact size"):
        ResearchArtifactStore(tmp_path / "rows").write_evaluation(EVALUATION_ID, too_many)

    too_large = frames()
    too_large["gate_evidence"] = {
        **too_large["gate_evidence"],  # type: ignore[dict-item]
        "gates": [
            {
                "code": "x" * 70_000,
                "state": "passed",
                "actual": 0.1,
                "threshold": 0.02,
                "hard": True,
                "reason": None,
            }
        ],
    }
    with pytest.raises(ValueError, match="artifact size"):
        ResearchArtifactStore(tmp_path / "bytes").write_evaluation(EVALUATION_ID, too_large)


def test_artifact_publication_fsyncs_files_and_directories_before_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[int] = []
    original = os.fsync

    def recording_fsync(descriptor: int) -> None:
        calls.append(descriptor)
        original(descriptor)

    monkeypatch.setattr(os, "fsync", recording_fsync)
    ResearchArtifactStore(tmp_path).write_evaluation(EVALUATION_ID, frames())

    assert len(calls) >= 8


def test_artifact_file_fsync_failure_cleans_unpublished_staging(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = ResearchArtifactStore(tmp_path)

    def fail_fsync(_descriptor: int) -> None:
        raise OSError("injected file fsync failure")

    monkeypatch.setattr(os, "fsync", fail_fsync)
    with pytest.raises(OSError, match="injected file fsync failure"):
        store.write_evaluation(EVALUATION_ID, frames())

    assert not (store.evaluations_root / EVALUATION_ID).exists()
    assert not list(store.evaluations_root.glob("*.staging-*"))


def test_artifact_retry_reestablishes_parent_fsync_after_post_rename_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = ResearchArtifactStore(tmp_path)
    original = artifact_module._fsync_directory

    def fail_publication_root(path: Path) -> None:
        if path == store.evaluations_root:
            raise OSError("injected parent fsync failure")
        original(path)

    monkeypatch.setattr(artifact_module, "_fsync_directory", fail_publication_root)
    with pytest.raises(OSError, match="injected parent fsync failure"):
        store.write_evaluation(EVALUATION_ID, frames())
    assert (store.evaluations_root / EVALUATION_ID).is_dir()

    calls: list[Path] = []

    def recording_fsync(path: Path) -> None:
        calls.append(path)
        original(path)

    monkeypatch.setattr(artifact_module, "_fsync_directory", recording_fsync)
    store.write_evaluation(EVALUATION_ID, frames())

    assert store.evaluations_root in calls
