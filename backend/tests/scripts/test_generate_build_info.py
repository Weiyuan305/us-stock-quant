from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest


def _module():  # type: ignore[no-untyped-def]
    path = Path(__file__).resolve().parents[3] / "scripts" / "generate-build-info.py"
    spec = importlib.util.spec_from_file_location("generate_build_info", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_build_info_is_reproducible_and_contains_no_dirty_guess() -> None:
    info = _module().generate(
        version="0.2.0",
        commit="a" * 40,
        dirty=False,
        release_url="https://github.com/Weiyuan305/us-stock-quant/releases",
        built_at="2026-08-31T00:00:00+00:00",
    )
    assert set(info) == {"version", "commit", "built_at", "target", "release_page_url"}
    assert info["target"] == "aarch64-apple-darwin"


@pytest.mark.parametrize(
    ("commit", "dirty", "url"),
    [
        ("a" * 39, False, "https://github.com/releases"),
        ("a" * 40, True, "https://github.com/releases"),
        ("a" * 40, False, "http://github.com/releases"),
    ],
)
def test_build_info_rejects_unreleasable_inputs(commit: str, dirty: bool, url: str) -> None:
    with pytest.raises(ValueError):
        _module().generate(version="0.2.0", commit=commit, dirty=dirty, release_url=url)
