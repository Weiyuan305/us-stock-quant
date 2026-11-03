from __future__ import annotations

import os

import pytest
from fastapi.testclient import TestClient

from us_stock_quant.api.app import create_app
from us_stock_quant.infrastructure.settings import ProviderSettings


def _dist(path):  # type: ignore[no-untyped-def]
    path.mkdir()
    (path / "assets").mkdir()
    (path / "index.html").write_text("<html>northstar-spa</html>", encoding="utf-8")
    (path / "assets/app-a1b2c3.js").write_text("export const app = true", encoding="utf-8")
    return path


def test_static_frontend_serves_spa_assets_and_never_masks_api_or_assets(tmp_path) -> None:  # type: ignore[no-untyped-def]
    dist = _dist(tmp_path / "dist")
    client = TestClient(
        create_app(
            runtime_path=tmp_path / "runtime",
            frontend_dist=dist,
            provider_settings=ProviderSettings(),
        )
    )

    assert "northstar-spa" in client.get("/today").text
    assert "northstar-spa" in client.get("/stocks/AAPL").text
    assert client.get("/assets/app-a1b2c3.js").text == "export const app = true"
    assert client.get("/assets/missing.js").status_code == 404
    api = client.get("/api/v1/health")
    assert api.status_code == 200 and api.headers["content-type"].startswith("application/json")
    assert client.get("/api/v1/not-real").status_code == 404
    assert "northstar-spa" not in client.get("/api/v1/not-real").text


def test_deep_link_resolves_relative_vite_assets_from_site_root(tmp_path) -> None:  # type: ignore[no-untyped-def]
    dist = _dist(tmp_path / "dist")
    (dist / "index.html").write_text(
        '<html><head><script src="./assets/app-a1b2c3.js"></script></head>'
        "<body>northstar-spa</body></html>",
        encoding="utf-8",
    )
    client = TestClient(
        create_app(
            runtime_path=tmp_path / "runtime",
            frontend_dist=dist,
            provider_settings=ProviderSettings(),
        )
    )

    response = client.get("/settings/providers")

    assert response.status_code == 200
    assert '<base href="/">' in response.text
    assert "northstar-spa" in response.text


def test_static_frontend_rejects_symlink_and_oversized_build(tmp_path) -> None:  # type: ignore[no-untyped-def]
    dist = _dist(tmp_path / "dist")
    linked = tmp_path / "linked"
    linked.symlink_to(dist, target_is_directory=True)
    with pytest.raises(ValueError, match="frontend build root is invalid"):
        create_app(
            runtime_path=tmp_path / "runtime-a",
            frontend_dist=linked,
            provider_settings=ProviderSettings(),
        )

    large = _dist(tmp_path / "large")
    with (large / "assets/large.bin").open("wb") as stream:
        stream.truncate(129 * 1024 * 1024)
    with pytest.raises(ValueError, match="frontend build exceeds fixed bounds"):
        create_app(
            runtime_path=tmp_path / "runtime-b",
            frontend_dist=large,
            provider_settings=ProviderSettings(),
        )

    hostile = _dist(tmp_path / "hostile")
    os.symlink(hostile / "index.html", hostile / "assets/linked.html")
    with pytest.raises(ValueError, match="frontend build member is invalid"):
        create_app(
            runtime_path=tmp_path / "runtime-c",
            frontend_dist=hostile,
            provider_settings=ProviderSettings(),
        )
