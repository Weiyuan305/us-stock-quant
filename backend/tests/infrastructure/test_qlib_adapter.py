from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from us_stock_quant.infrastructure.qlib_adapter import (
    QlibAdapter,
    QlibRunRequest,
    QlibRunResult,
)


def _request(root: Path) -> QlibRunRequest:
    dataset = root / "input" / "bars.parquet"
    dataset.parent.mkdir(parents=True)
    dataset.write_bytes(b"PAR1")
    return QlibRunRequest(
        root=root,
        dataset_path=dataset,
        context_snapshot_id="context-live-1",
        dataset_checksum="a" * 64,
        feature_family="qlib-alpha158-v1",
        train_end="2024-01-31",
        validation_end="2024-07-31",
        test_end="2025-01-31",
        seeds=tuple(range(20)),
    )


def test_status_is_environment_honest_without_importing_qlib() -> None:
    missing = QlibAdapter(module_finder=lambda _name: None)
    installed = QlibAdapter(module_finder=lambda _name: object())

    assert missing.status() == {
        "installed": False,
        "required_for_capital_reference": True,
        "message": "Qlib validation is unavailable.",
    }
    assert installed.status() == {
        "installed": True,
        "required_for_capital_reference": True,
        "message": "Qlib validation is available.",
    }


def test_request_requires_exact_alpha158_and_twenty_unique_seeds(tmp_path: Path) -> None:
    request = _request(tmp_path)
    assert request.seeds == tuple(range(20))

    with pytest.raises(ValueError, match="twenty"):
        QlibRunRequest(**{**request.to_constructor(), "seeds": (1, 2)})
    with pytest.raises(ValueError, match="feature family"):
        QlibRunRequest(**{**request.to_constructor(), "feature_family": "alpha-ish"})


def test_request_rejects_paths_outside_owned_root_and_symlinks(tmp_path: Path) -> None:
    request = _request(tmp_path / "owned")
    outside = tmp_path / "outside.parquet"
    outside.write_bytes(b"PAR1")
    with pytest.raises(ValueError, match="owned root"):
        QlibRunRequest(**{**request.to_constructor(), "dataset_path": outside})

    link = request.root / "input" / "linked.parquet"
    link.symlink_to(outside)
    with pytest.raises(ValueError, match="regular file"):
        QlibRunRequest(**{**request.to_constructor(), "dataset_path": link})


def test_run_uses_isolated_worker_and_validates_canonical_result(tmp_path: Path) -> None:
    request = _request(tmp_path)

    def runner(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        assert command[:3] == ["/python", "-m", "us_stock_quant.infrastructure.qlib_worker"]
        assert kwargs["cwd"] == request.root
        assert kwargs["timeout"] == 1800
        request_path = Path(command[3])
        result_path = Path(command[4])
        payload = json.loads(request_path.read_text(encoding="utf-8"))
        assert payload["dataset_checksum"] == "a" * 64
        result = QlibRunResult.completed(
            request=request,
            qlib_version="0.9.7",
            linear_rank_ic=0.021,
            lightgbm_rank_ics=tuple(0.022 + seed / 10_000 for seed in request.seeds),
            feature_count=158,
            train_rows=100_000,
            validation_rows=20_000,
            test_rows=20_000,
            artifact_checksum="b" * 64,
        )
        result_path.write_text(json.dumps(result.to_json(), sort_keys=True), encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, "", "")

    adapter = QlibAdapter(
        module_finder=lambda _name: object(),
        python_executable="/python",
        runner=runner,
    )
    result = adapter.run(request)

    assert result.status == "completed"
    assert result.seed_count == 20
    assert result.median_lightgbm_rank_ic > 0.022
    assert result.incremental_rank_ic > 0
    assert not (request.root / "qlib-request.json").exists()


def test_run_maps_worker_failures_to_fixed_safe_codes(tmp_path: Path) -> None:
    request = _request(tmp_path)

    def failed(command: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 2, "api_key=do-not-leak", "secret traceback")

    adapter = QlibAdapter(
        module_finder=lambda _name: object(),
        python_executable="/python",
        runner=failed,
    )
    result = adapter.run(request)

    assert result.status == "failed"
    assert result.reason_code == "qlib_worker_failed"
    assert "secret" not in repr(result)
    assert "do-not-leak" not in repr(result)


def test_missing_qlib_is_structured_unavailable(tmp_path: Path) -> None:
    request = _request(tmp_path)
    result = QlibAdapter(module_finder=lambda _name: None).run(request)

    assert result.status == "unavailable"
    assert result.reason_code == "qlib_not_installed"
    assert result.seed_count == 0
