from fastapi.testclient import TestClient

from us_stock_quant.api.app import create_app


def test_health_returns_versioned_service_identity(tmp_path) -> None:  # type: ignore[no-untyped-def]
    response = TestClient(create_app(runtime_path=tmp_path)).get("/api/v1/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "service": "us-stock-quant",
        "api_version": "v1",
    }
