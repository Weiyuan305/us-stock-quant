from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from us_stock_quant.infrastructure.research_artifacts import ResearchArtifactStore

EVALUATION_ID = "a" * 64


def frames(seed: float = 1.0) -> dict[str, object]:
    return {
        "rolling_metrics": pd.DataFrame(
            [{"session": "2026-08-17", "rank_ic": seed, "value": None}]
        ),
        "quintile_returns": pd.DataFrame(
            [{"session": "2026-08-17", "quintile": 5, "return_value": seed}]
        ),
        "neutralization_residuals": pd.DataFrame(
            [{"session": "2026-08-17", "residual_rank_ic": seed}]
        ),
        "gate_evidence": {"gates": [{"code": "minimum_rank_ic_20d", "state": "passed"}]},
        "evaluation_metadata": {
            "schema_version": 1,
            "mode": "live",
            "evaluation_id": EVALUATION_ID,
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
    store.write_evaluation(other, frames())
    other_root = tmp_path / "research" / "factor-evaluations" / other
    (other_root / "extra.txt").write_text("not allowed", encoding="utf-8")
    with pytest.raises(ValueError, match="artifact members"):
        store.read_evaluation(other)

    third = "c" * 64
    store.write_evaluation(third, frames())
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
